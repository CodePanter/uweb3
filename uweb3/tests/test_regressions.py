"""Regression tests for the compatibility and boundary cleanup."""

import json
import tempfile
import unittest
from pathlib import Path

from uweb3 import templateparser as tp
from uweb3.libs.safestring import (
    HTMLsafestring,
    JSONsafestring,
    SQLSAFE,
    Unsafestring,
    URLqueryargumentsafestring,
    URLsafestring,
    EmailAddresssafestring,
)


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.parser = tp.Parser()
        self.visitor = self.parser.astvisitor

    def test_constants(self):
        for expression, expected in [
            ("1", 1),
            ("1.5", 1.5),
            ("2j", 2j),
            ('"test"', "test"),
            ("True", True),
            ("None", None),
            ("None is None", True),
        ]:
            with self.subTest(expression=expression):
                self.assertEqual(tp.LimitedEval(expression, self.visitor), expected)
        for expression in ['b"x"', "..."]:
            with self.assertRaises(tp.TemplateEvaluationError):
                tp.LimitedEval(expression, self.visitor)

    def test_recursive_validation(self):
        self.assertEqual(tp.LimitedEval("max(1, abs(-2))", self.visitor), 2)
        for expression in [
            "abs(sum((1, 2)))",
            "abs([1])",
            "abs((1).real)",
            'abs(b"x")',
            "abs(1, *[2])",
            "abs(__builtins__)",
        ]:
            with self.subTest(expression=expression):
                with self.assertRaises(tp.TemplateEvaluationError):
                    tp.LimitedEval(expression, self.visitor)

    def test_builtin_namespace_not_inserted(self):
        self.assertEqual(tp.LimitedEval("abs(-1)", self.visitor), 1)
        self.assertNotIn("__builtins__", self.visitor.whitelists["functions"])
        self.assertNotIn("__builtins__", tp.EVALWHITELIST["functions"])
        with self.assertRaises(NameError):
            tp.LimitedEval("sum", self.visitor)

    def test_type_names_and_math_keywords(self):
        self.assertTrue(tp.LimitedEval("isinstance(1, int)", self.visitor))
        self.assertTrue(tp.LimitedEval("isclose(1, 1, abs_tol=0.1)", self.visitor))

    def test_lazy_short_circuit(self):
        self.assertEqual(
            self.parser.ParseString(
                "{{ if False and [missing] }}bad{{ else }}ok{{ endif }}"
            ),
            "ok",
        )
        self.assertEqual(
            self.parser.ParseString("{{ if True or [missing] }}ok{{ endif }}"), "ok"
        )

    def test_append_whitelist_isolated_and_applied_to_cached_template(self):
        template = tp.Template(
            "{{ if custom(3) == 4 }}yes{{ endif }}", parser=self.parser
        )
        self.parser.SetEvalWhitelist(
            {"functions": {"custom": lambda x: x + 1}}, append=True
        )
        self.assertEqual(template.Parse(), "yes")
        self.assertEqual(
            self.parser.ParseString("{{ if custom(2) == 3 }}yes{{ endif }}"), "yes"
        )
        self.assertNotIn("custom", tp.EVALWHITELIST["functions"])
        with self.assertRaises(tp.TemplateEvaluationError):
            tp.Parser().ParseString("{{ if custom(2) }}bad{{ endif }}")
        self.parser.SetEvalWhitelist()
        with self.assertRaises(tp.TemplateEvaluationError):
            template.Parse()

    def test_filter_args_arithmetic_and_no_scope(self):
        self.assertEqual(tp.EvaluateFilterArguments('5 * 4, "a,b"'), (20, "a,b"))
        with self.assertRaises(tp.TemplateNameError):
            tp.EvaluateFilterArguments("missing")
        with self.assertRaises(tp.TemplateNameError):
            tp.EvaluateFilterArguments("abs(2)")


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.parser = tp.Parser()

    def test_foreign_context_is_encoded(self):
        value = JSONsafestring.from_value("<b>example</b>")
        expected = "&quot;&lt;b&gt;example&lt;/b&gt;&quot;"
        self.assertEqual(self.parser.ParseString("[value]", value=value), expected)
        self.assertEqual(
            self.parser.ParseString("{{ if True }}[value]{{ endif }}", value=value),
            expected,
        )
        self.assertEqual(
            self.parser.ParseString(
                "{{ for item in [values] }}[item]{{ endfor }}", values=[value]
            ),
            expected,
        )

    def test_url_representation_preserved(self):
        value = URLsafestring(
            "https://example.test/?q=two%20words&next=yes", unsafe=True
        )
        self.assertEqual(
            self.parser.ParseString('<a href="[value]">x</a>', value=value),
            '<a href="https://example.test/?q=two%20words&amp;next=yes">x</a>',
        )
        query = URLqueryargumentsafestring("a & b", unsafe=True)
        self.assertEqual(self.parser.ParseString("[value]", value=query), "a+%26+b")

    def test_trusted_html_and_explicit_raw(self):
        self.assertEqual(
            self.parser.ParseString("[value]", value=HTMLsafestring("<b>x</b>")),
            "<b>x</b>",
        )
        self.assertEqual(
            self.parser.ParseString("[value|raw]", value="<b>x</b>"), "<b>x</b>"
        )
        self.assertEqual(
            self.parser.ParseString("[value]", value=Unsafestring("<b>x</b>")),
            "<b>x</b>",
        )

    def test_missing_tag_with_filter_is_encoded(self):
        self.assertEqual(
            self.parser.ParseString('[value|limit("<b>")]'),
            "[value|limit(&quot;&lt;b&gt;&quot;)]",
        )

    def test_presence_negative(self):
        tpl = "{{ ifnotpresent [tag] }}missing{{ else }}present{{ endif }}"
        self.assertEqual(self.parser.ParseString(tpl), "missing")
        self.assertEqual(self.parser.ParseString(tpl, tag=None), "present")

    def test_private_indices_not_silently_removed(self):
        value = {"__private__": "blocked", "_key": "visible"}
        self.assertEqual(
            self.parser.ParseString("[tag:__private__|raw]", tag=value),
            "[tag:__private__|raw]",
        )
        self.assertEqual(self.parser.ParseString("[tag:_key]", tag=value), "visible")

        class Record:
            _private = "blocked"

        self.assertEqual(
            self.parser.ParseString("[tag:_private]", tag=Record()), "[tag:_private]"
        )

    def test_containment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "templates"
            sibling = Path(directory) / "templates-other"
            root.mkdir()
            sibling.mkdir()
            (root / "ok").write_text("ok")
            (sibling / "outside").write_text("outside")
            parser = tp.Parser(path=str(root))
            self.assertEqual(parser.Parse("ok"), "ok")
            with self.assertRaises(tp.TemplateReadError):
                parser.Parse("../templates-other/outside")
            (root / "link").symlink_to(sibling / "outside")
            with self.assertRaises(tp.TemplateReadError):
                parser.Parse("link")

    def test_dictoutput_empty_parser(self):
        parser = tp.Parser(dictoutput=True)
        result = parser.ParseString("hello [name]", name="world")
        self.assertEqual(result["tags"]["[name]"], "world")

    def test_filter_closure_for_loop(self):
        name = "regression-limit"
        self.parser.RegisterFunction(name, lambda n: lambda seq: seq[:n])
        try:
            self.assertEqual(
                self.parser.ParseString(
                    "{{ for item in [items|regression-limit(2)] }}[item]{{ endfor }}",
                    items=["a", "b", "c"],
                ),
                "ab",
            )
        finally:
            self.parser.tag_functions.pop(name)

    def test_jit_no_retry_after_internal_error(self):
        calls = []

        def function(**kwargs):
            calls.append(kwargs)
            raise TypeError("from function body")

        tag = tp.JITTag(function)
        with self.assertRaisesRegex(TypeError, "from function body"):
            tag(key="value")
        self.assertEqual(len(calls), 1)
        self.assertEqual(tp.JITTag(lambda: "ok")(ignored=1), "ok")


class SafeStringTests(unittest.TestCase):
    def test_unsafe_flag(self):
        self.assertEqual(HTMLsafestring("<b>", unsafe=False), "<b>")
        self.assertEqual(HTMLsafestring("<b>", unsafe=True), "&lt;b&gt;")
        self.assertEqual(JSONsafestring("false", unsafe=False), "false")

    def test_join_and_format_preserve_type(self):
        joined = HTMLsafestring(", ").join(("<a>", HTMLsafestring("<b>")))
        self.assertIsInstance(joined, HTMLsafestring)
        self.assertEqual(joined, "&lt;a&gt;, <b>")
        formatted = HTMLsafestring("<b>{}</b>").format("<i>")
        self.assertIsInstance(formatted, HTMLsafestring)
        self.assertEqual(formatted, "<b>&lt;i&gt;</b>")
        self.assertIs(formatted.__html__(), formatted)

    def test_conversion_and_composition(self):
        query = URLqueryargumentsafestring("a & b", unsafe=True)
        self.assertEqual(HTMLsafestring.compose(query), "a+%26+b")
        self.assertEqual(HTMLsafestring.convert(query), "a &amp; b")
        self.assertEqual(HTMLsafestring("") + query, "a &amp; b")

    def test_json_complete_values(self):
        for value in ("text", None, 42, {"x": "<b>"}, ["a", "b"]):
            self.assertEqual(json.loads(JSONsafestring.from_value(value)), value)

    def test_email_address_long_tld(self):
        self.assertEqual(
            EmailAddresssafestring("name@example.technology", unsafe=True),
            "name@example.technology",
        )
        with self.assertRaises(ValueError):
            EmailAddresssafestring("not an email", unsafe=True)

    def test_sql_legacy_warning_and_unescape_tail(self):
        with self.assertWarns(DeprecationWarning):
            value = SQLSAFE("SELECT ? AS name", unsafe=True, values=("a\tb",))
        self.assertEqual(SQLSAFE.unescape(value), "SELECT 'a\tb' AS name")
