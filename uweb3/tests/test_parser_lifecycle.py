"""Persistent parser policy and render-local JIT regression tests."""

import tempfile
from pathlib import Path
import unittest

from uweb3 import templateparser as tp


class ParserLifecycle(unittest.TestCase):
    def setUp(self):
        self.parser = tp.Parser()

    def test_jit_definition_persists_but_results_do_not(self):
        calls = []

        def function(**values):
            calls.append(values["name"])
            return values["name"]

        jit = self.parser.JITTag(function)
        self.parser.RegisterTag("dynamic", jit, persistent=True)
        self.parser.BeginRequest()
        self.assertEqual(
            self.parser.ParseString("[dynamic] [dynamic]", name="first"), "first first"
        )
        self.assertEqual(calls, ["first"])
        self.parser.EndRequest()
        self.parser.BeginRequest()
        self.assertIs(self.parser.tags["dynamic"], jit)
        self.assertEqual(self.parser.ParseString("[dynamic]", name="second"), "second")
        self.assertEqual(calls, ["first", "second"])
        self.assertEqual(vars(jit), {"wrapped": function})

    def test_false_and_none_results_are_memoized(self):
        for result in (False, None, 0, ""):
            with self.subTest(result=result):
                calls = []

                def function():
                    calls.append(True)
                    return result

                jit = self.parser.JITTag(function)
                self.assertEqual(
                    self.parser.ParseString("[x]-[x]", x=jit),
                    f"{result}-{result}",
                )
                self.assertEqual(len(calls), 1)
                self.parser.ParseString("[x]", x=jit)
                self.assertEqual(len(calls), 2)

    def test_new_render_even_within_one_request_has_new_jit_results(self):
        self.parser.BeginRequest()
        jit = self.parser.JITTag(lambda **values: values["name"])
        self.parser.RegisterTag("dynamic", jit, persistent=True)
        self.assertEqual(self.parser.ParseString("[dynamic]", name="first"), "first")
        self.assertEqual(self.parser.ParseString("[dynamic]", name="second"), "second")
        self.parser.EndRequest()

    def test_jit_is_lazy_and_scope_cleans_up_on_error(self):
        calls = []

        def function(**values):
            calls.append(values["name"])
            return values["name"]

        jit = self.parser.JITTag(function)
        self.assertEqual(
            self.parser.ParseString(
                "{{ if False }}[dynamic]{{ endif }}ok", dynamic=jit
            ),
            "ok",
        )
        self.assertEqual(calls, [])
        with self.assertRaises(tp.TemplateFunctionError):
            self.parser.ParseString(
                "[dynamic][dynamic|unknown]", dynamic=jit, name="first"
            )
        self.assertEqual(calls, ["first"])
        self.assertEqual(
            self.parser.ParseString("[dynamic]", dynamic=jit, name="second"), "second"
        )
        self.assertEqual(calls, ["first", "second"])

    def test_direct_jit_calls_do_not_retain_results(self):
        calls = []

        def function():
            calls.append(True)
            return len(calls)

        jit = self.parser.JITTag(function)
        self.assertEqual(jit(), 1)
        self.assertEqual(jit(), 2)

    def test_inline_template_shares_render_scope_and_filter_registry(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "page").write_text("[dynamic|double]{{ inline child }}")
            (Path(root) / "child").write_text("[dynamic|double]")
            parser = tp.Parser(root)
            parser.RegisterFunction("double", lambda value: value * 2)
            calls = []

            def function():
                calls.append(True)
                return "x"

            jit = parser.JITTag(function)
            parser.RegisterTag("dynamic", jit, persistent=True)
            self.assertEqual(parser.Parse("page"), "xxxx")
            self.assertEqual(len(calls), 1)
            self.assertEqual(parser.Parse("page"), "xxxx")
            self.assertEqual(len(calls), 2)

    def test_nested_explicit_render_restores_outer_state(self):
        jit = self.parser.JITTag(lambda **values: values["name"])

        def inner(value):
            return self.parser.ParseString("[dynamic]", dynamic=jit, name="inner")

        self.parser.RegisterFunction("inner", inner)
        self.assertEqual(
            self.parser.ParseString(
                "[dynamic] [trigger|inner] [dynamic]",
                trigger="x",
                dynamic=jit,
                name="outer",
            ),
            "outer inner outer",
        )

    def test_function_registry_is_per_parser_and_live_for_cached_templates(self):
        other = tp.Parser()
        self.parser.RegisterFunction("custom", lambda value: "A" + value)
        other.RegisterFunction("custom", lambda value: "B" + value)
        template = tp.Template("[name|custom]", parser=self.parser)
        self.assertEqual(template.Parse(name="x"), "Ax")
        self.assertEqual(other.ParseString("[name|custom]", name="x"), "Bx")
        self.parser.RegisterFunction("custom", lambda value: "C" + value)
        self.assertEqual(template.Parse(name="x"), "Cx")
        with self.assertRaises(tp.TemplateFunctionError):
            tp.Parser().ParseString("[name|custom]", name="x")

    def test_global_defaults_only_affect_future_parsers(self):
        tp.Parser.RegisterDefaultFunction("test_default_function", str.upper)
        try:
            self.assertEqual(
                tp.Parser().ParseString("[name|test_default_function]", name="x"), "X"
            )
            self.assertEqual(
                tp.Template("[name|test_default_function]").Parse(name="x"), "X"
            )
            with self.assertRaises(tp.TemplateFunctionError):
                self.parser.ParseString("[name|test_default_function]", name="x")
        finally:
            tp.TAG_FUNCTIONS.pop("test_default_function")

    def test_begin_end_are_idempotent_and_preserve_policy(self):
        self.parser.RegisterTag("fixed", "x", persistent=True)
        self.parser.RegisterFunction("custom", str.upper)
        self.parser.SetEvalWhitelist(
            {"functions": {"allowed": lambda: True}}, append=True
        )
        self.parser.BeginRequest(dictoutput=True)
        self.parser.RegisterTag("secret", "private")
        self.parser.BeginRequest()
        self.assertFalse(self.parser.dictoutput)
        self.assertEqual(self.parser.requesttags, {})
        self.parser.EndRequest()
        self.parser.EndRequest()
        self.assertEqual(
            self.parser.ParseString("{{ if allowed() }}[fixed|custom]{{ endif }}"), "X"
        )

    def test_jit_in_condition_and_rendered_tag_shares_value(self):
        calls = []

        def value():
            calls.append(True)
            return "yes"

        self.assertEqual(
            self.parser.ParseString(
                '{{ if [dynamic] == "yes" }}[dynamic]{{ endif }}',
                dynamic=self.parser.JITTag(value),
            ),
            "yes",
        )
        self.assertEqual(len(calls), 1)
