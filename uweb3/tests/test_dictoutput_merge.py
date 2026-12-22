"""Regression tests for the unified HTML and dictionary render traversal."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from uweb3 import templateparser as tp


def compose(result, source=None):
    """Reference client compositor; no evaluation or second escaping."""
    if "parts" in result:
        return "".join(
            part if isinstance(part, str) else part["value"] for part in result["parts"]
        )
    source = result.get("templatecontent", source)
    tags = result.get("tags", result.get("replacements", {}))
    return tp.Template.TAG.sub(lambda match: tags.get(match[0], match[0]), source)


class DictOutputMergeTests(unittest.TestCase):
    def assertParity(self, template, **values):
        parser = tp.Parser()
        expected = parser.ParseString(template, **values)
        parser.BeginRequest(noparse=True)
        result = parser.ParseString(template, **values)
        # Test that the result survives transport rather than relying on
        # Python-only SafeString attributes or types.
        result = json.loads(json.dumps(result, ensure_ascii=False))
        self.assertEqual(compose(result), expected)
        return result

    def test_aliases_and_mode_reset(self):
        for kwargs in ({"noparse": True}, {"dictoutput": True}):
            parser = tp.Parser(**kwargs)
            self.assertTrue(parser.noparse)
            self.assertTrue(parser.dictoutput)
            self.assertIsInstance(parser.ParseString("[v]", v="x"), dict)
            parser.noparse = False
            self.assertEqual(parser.ParseString("[v]", v="x"), "x")
            parser.dictoutput = True
            self.assertTrue(parser.noparse)
            parser.EndRequest()
            self.assertFalse(parser.noparse)
        self.assertEqual(
            tp.Template("[v]", noparse=True).Parse(v="x")["tags"], {"[v]": "x"}
        )

    def test_flat_output_contract_and_formatting(self):
        template = '<a href="/[v|urlpath]">[v]</a>[raw|raw][missing]'
        result = self.assertParity(template, v="Curaçao & +", raw="<b>trusted</b>")
        self.assertEqual(
            result,
            {
                "templatecontent": template,
                "tags": {
                    "[v|urlpath]": "Cura%C3%A7ao%20%26%20%2B",
                    "[v]": "Curaçao &amp; +",
                    "[raw|raw]": "<b>trusted</b>",
                    "[missing]": "[missing]",
                },
            },
        )

    def test_unselected_branch_does_not_evaluate_or_disclose(self):
        parser = tp.Parser(dictoutput=True)

        def fail():
            self.fail("Inactive JIT tag was called")

        result = parser.ParseString(
            "{{ if [show] }}[secret|unknown]{{ elif False }}[also_secret]"
            "{{ else }}ok [public]{{ endif }}",
            show=False,
            secret=parser.JITTag(fail),
            also_secret="hidden",
            public="<visible>",
        )
        self.assertEqual(compose(result), "ok &lt;visible&gt;")
        self.assertEqual(result["tags"], {"[public]": "&lt;visible&gt;"})
        self.assertNotIn("hidden", json.dumps(result))
        self.assertNotIn("parts", parser.ParseString("plain text"))

    def test_nested_loop_scope_and_conditionals(self):
        source = (
            "{{ for row in [rows] }}{{ if [row:show] }}"
            "<p>[row:name]{{ for item in [row:items] }}[item] "
            "{{ endfor }}</p>{{ else }}hidden{{ endif }}{{ endfor }}"
        )
        rows = [
            {"show": True, "name": "Alice", "items": ["a", "b"]},
            {"show": False, "name": "private", "items": ["private2"]},
            {"show": True, "name": "Bob", "items": ["c"]},
        ]
        result = self.assertParity(source, rows=rows)
        self.assertEqual(compose(result), "<p>Alicea b </p>hidden<p>Bobc </p>")
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("[item]", result["tags"])
        self.assertNotIn("[row:name]", result["tags"])

    def test_one_shot_generator_and_jit_once(self):
        parser = tp.Parser(dictoutput=True)
        calls = []

        def values():
            calls.append("jit")
            return iter(["<a>", "<b>"])

        result = parser.ParseString(
            "{{ for item in [items] }}[item]{{ endfor }}", items=parser.JITTag(values)
        )
        self.assertEqual(compose(result), "&lt;a&gt;&lt;b&gt;")
        self.assertEqual(calls, ["jit"])

    def test_repeated_filter_can_produce_different_values(self):
        parser = tp.Parser(dictoutput=True)
        count = iter([1, 2])
        parser.RegisterFunction("count", lambda _: next(count))
        result = parser.ParseString("[v|count]-[v|count]", v="x")
        self.assertEqual(compose(result), "1-2")
        self.assertNotIn("[v|count]", result["tags"])

    def test_no_recursive_replacement(self):
        result = self.assertParity("[a] [b]", a="[b]", b="second")
        self.assertEqual(compose(result), "[b] second")

    def test_empty_loops_and_presence(self):
        self.assertEqual(
            compose(
                self.assertParity(
                    "{{ for item in [items] }}[item]{{ endfor }}", items=[]
                )
            ),
            "",
        )
        self.assertEqual(
            compose(
                self.assertParity(
                    "{{ ifnotpresent [name] }}missing{{ else }}[name]{{ endif }}"
                )
            ),
            "missing",
        )

    def test_cached_inline_and_source_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            source = "head {{ inline nested/item }} end"
            (root / "page").write_text(source, encoding="utf-8")
            child = root / "nested" / "item"
            child.write_text("[v]", encoding="utf-8")
            parser = tp.Parser(root)
            html = parser.Parse("page", v="<value>")
            self.assertEqual(html, "head &lt;value&gt; end")
            cached = parser["page"]
            parser.BeginRequest(dictoutput=True)
            data = parser.Parse("page", v="<value>")
            self.assertEqual(data["template"], "page")
            self.assertEqual(data["template_hash"], tp.HashContent(source))
            self.assertEqual(compose(data), html)
            self.assertEqual(data["content_hash"], html.content_hash)
            child.write_text("<b>[v]</b>", encoding="utf-8")
            changed = parser.Parse("page", v="new")
            self.assertEqual(compose(changed), "head <b>new</b> end")
            self.assertEqual(changed["template_hash"], data["template_hash"])
            self.assertNotEqual(changed["content_hash"], data["content_hash"])
            self.assertNotEqual(changed["page_hash"], data["page_hash"])
            self.assertIs(parser["page"], cached)
            parser.EndRequest()
            self.assertEqual(parser.Parse("page", v="new"), compose(changed))
            (root / "page").write_text("changed [v]", encoding="utf-8")
            parser.BeginRequest(dictoutput=True)
            data = parser.Parse("page", v="new")
            self.assertEqual(data["template_hash"], tp.HashContent("changed [v]"))
            self.assertEqual(compose(data, "changed [v]"), "changed new")
            self.assertNotIn("parts", data)
            self.assertIs(parser["page"], cached)

    def test_return_raw_template_still_has_content_hash(self):
        parser = tp.Parser(noparse=True)
        calls = []
        source = "{{ if True }}[v]{{ endif }}"
        raw = parser.ParseString(
            source,
            returnRawTemplate=True,
            v=parser.JITTag(lambda: calls.append(1) or "x"),
        )
        self.assertIsInstance(raw, tp.HTMLsafestring)
        self.assertEqual(raw, source)
        self.assertEqual(raw.content_hash, hashlib.md5(b"x").hexdigest())
        self.assertEqual(calls, [1])

    def test_file_template_with_absolute_path_has_no_path_in_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "page"
            path.write_text("text [x]", encoding="utf-8")
            result = tp.FileTemplate(path, dictoutput=True).Parse(x="value")
            self.assertEqual(compose(result), "text value")
            self.assertNotIn(directory, json.dumps(result))

    def test_request_tags_and_jit_do_not_survive_render_or_request(self):
        parser = tp.Parser(noparse=True)
        calls = []
        parser.RegisterTag(
            "dynamic",
            parser.JITTag(lambda **kw: calls.append(kw["value"]) or kw["value"]),
            persistent=True,
        )
        parser.RegisterTag("secret", "first")
        result = parser.ParseString("[dynamic] [dynamic] [secret]", value="a")
        self.assertEqual(compose(result), "a a first")
        self.assertEqual(calls, ["a"])
        parser.EndRequest()
        parser.BeginRequest(noparse=True)
        result = parser.ParseString("[dynamic] [secret]", value="b")
        self.assertEqual(compose(result), "b [secret]")
        self.assertEqual(calls, ["a", "b"])


if __name__ == "__main__":
    unittest.main()
