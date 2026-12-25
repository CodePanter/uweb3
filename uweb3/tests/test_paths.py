"""Filesystem boundary and view integration tests (framework dependencies stubbed)."""

import importlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from uweb3.libs.paths import BasePath, PathOutsideBase
from uweb3 import templateparser


class Paths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "static"
        self.other = Path(self.tmp.name) / "static-private"
        self.root.mkdir()
        self.other.mkdir()
        (self.root / "sub").mkdir()
        (self.root / "sub" / "ok.txt").write_text("ok")
        (self.other / "secret.txt").write_text("private")
        self.base = BasePath(self.root)

    def test_normal_and_url_paths(self):
        for path in ("sub/ok.txt", "/sub/ok.txt"):
            with self.base.open(path, url_path=True) as file:
                self.assertEqual(file.read(), b"ok")
        with self.assertRaises(PathOutsideBase):
            self.base.resolve("/sub/ok.txt")

    def test_reject_invalid_resource_paths(self):
        for path in (
            "",
            ".",
            "/",
            "//sub/ok.txt",
            "../static-private/secret.txt",
            "sub/../sub/ok.txt",
            "C:/file",
            r"sub\ok.txt",
            "sub/\0file",
            "sub/\nfile",
            str(self.other / "secret.txt"),
        ):
            with self.subTest(path=path):
                with self.assertRaises(PathOutsideBase):
                    self.base.resolve(path, url_path=False)

    def test_internal_symlink_external_symlink(self):
        (self.root / "inside").symlink_to(self.root / "sub" / "ok.txt")
        (self.root / "outside").symlink_to(self.other / "secret.txt")
        with self.base.open("inside") as file:
            self.assertEqual(file.read(), b"ok")
        with self.assertRaises(PathOutsideBase):
            self.base.open("outside")
        (self.root / "foreign").symlink_to(self.other, target_is_directory=True)
        with self.assertRaises(PathOutsideBase):
            self.base.open("foreign/secret.txt")

    def test_regular_files_only(self):
        with self.assertRaises(PathOutsideBase):
            self.base.open("sub")
        os.mkfifo(self.root / "fifo")
        with self.assertRaises(PathOutsideBase):
            self.base.open("fifo")

    def test_missing_and_readonly(self):
        with self.assertRaises(FileNotFoundError):
            self.base.open("missing")
        with self.assertRaises(ValueError):
            self.base.open("sub/ok.txt", "w")

    def test_symlink_swap_after_resolution(self):
        target = self.root / "sub" / "ok.txt"
        original_resolve = self.base.resolve

        def resolve_then_swap(resource, **kwargs):
            result = original_resolve(resource, **kwargs)
            target.unlink()
            target.symlink_to(self.other / "secret.txt")
            return result

        with patch.object(self.base, "resolve", side_effect=resolve_then_swap):
            with self.assertRaises((PathOutsideBase, OSError)):
                self.base.open("sub/ok.txt")

    def test_cached_template_cannot_reload_external_symlink(self):
        parser = templateparser.Parser(self.root)
        self.assertEqual(parser.Parse("sub/ok.txt"), "ok")
        (self.root / "sub" / "ok.txt").unlink()
        (self.root / "sub" / "ok.txt").symlink_to(self.other / "secret.txt")
        with self.assertRaises(templateparser.TemplateReadError):
            parser.Parse("sub/ok.txt")

    def test_literal_percent_is_not_decoded_by_filesystem_layer(self):
        (self.root / "%2e%2e").write_text("literal")
        with self.base.open("%2e%2e") as file:
            self.assertEqual(file.read(), b"literal")


class StubResponse:
    def __init__(self, content, content_type=None, httpcode=200, headers=None):
        self.content = content
        self.content_type = content_type
        self.httpcode = httpcode
        self.headers = headers or {}


class Views(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Only the uploaded view and template modules are available. Stub the
        # unavailable framework services, not the path handling or templates.
        response = types.ModuleType("uweb3.response")
        response.Response = StubResponse
        connections = types.ModuleType("uweb3.connections")
        connections.ConnectionManager = lambda *args: types.SimpleNamespace(
            PostRequest=lambda: None
        )
        magic = types.ModuleType("magic")
        magic.from_buffer = lambda data, mime=True: "application/octet-stream"
        pymysql = types.ModuleType("pymysql")
        pymysql.Error = RuntimeError
        with patch.dict(
            sys.modules,
            {
                "uweb3.response": response,
                "uweb3.connections": connections,
                "magic": magic,
                "pymysql": pymysql,
            },
        ):
            cls.view = importlib.import_module("uweb3.pagemaker")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "static").mkdir()
        (self.root / "templates").mkdir()
        (self.root / "static-private").mkdir()
        (self.root / "static" / "file.txt").write_bytes("héllo\r\n".encode())
        (self.root / "static-private" / "secret").write_text("private")
        (self.root / "templates" / "page").write_text("hello [name]")
        self.cls = type(
            "App",
            (self.view.SparseAsyncPages,),
            {"PERSISTENT": self.view.CacheStorage()},
        )

    def request(self, noparse=False):
        return types.SimpleNamespace(
            vars={"cookie": {}, "get": {}},
            env={"PATH_INFO": "/example"},
            noparse=noparse,
        )

    def make_view(self, noparse=False, root=None, config=None):
        return self.cls(
            self.request(noparse), executing_path=str(root or self.root), config=config
        )

    def test_static_bytes_and_metadata(self):
        view = self.make_view()
        result = view.Static("/file.txt")
        self.assertEqual(result.content, "héllo\r\n".encode())
        self.assertEqual(result.headers["content-length"], len(result.content))
        self.assertTrue(result.headers["last-modified"].endswith("GMT"))
        self.assertEqual(result.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(result.content_type, "text/plain; charset=utf-8")

    def test_static_rejects_double_leading_slash(self):
        view = self.make_view()
        private = self.root / "static-private" / "secret"
        # Model the older Static() implementation without accessing host data.
        supplied = "/" + str(private)
        old_relative = os.path.abspath(os.path.join(os.path.sep, supplied))[1:]
        self.assertTrue(os.path.isabs(old_relative))
        self.assertEqual(os.path.join(view.PUBLIC_DIR, old_relative), str(private))
        for prefix in ("/", "//", "///"):
            result = view.Static(prefix + str(private))
            self.assertEqual(result.httpcode, 404)
            self.assertNotEqual(result.content, b"private")

    def test_static_rejects_traversal_and_directories(self):
        view = self.make_view()
        for path in ("../static-private/secret", "/", "missing"):
            self.assertEqual(view.Static(path).httpcode, 404)
        (self.root / "static" / "link").symlink_to(
            self.root / "static-private" / "secret"
        )
        self.assertEqual(view.Static("link").httpcode, 404)
        self.assertEqual(
            view._NotFound("anything").content_type, "text/plain; charset=utf-8"
        )

    def test_instance_roots_not_mutated(self):
        a = self.make_view()
        other = self.root / "second"
        (other / "static").mkdir(parents=True)
        (other / "templates").mkdir()
        (other / "static" / "file.txt").write_text("second")
        b = self.make_view(root=other)
        self.assertEqual(self.cls.PUBLIC_DIR, "static")
        self.assertEqual(self.cls.TEMPLATE_DIR, "templates")
        self.assertNotEqual(a.PUBLIC_DIR, b.PUBLIC_DIR)
        self.assertEqual(b.Static("file.txt").content, b"second")

    def test_relative_template_configuration(self):
        (self.root / "custom").mkdir()
        (self.root / "custom" / "hello").write_text("custom")
        cfg = types.SimpleNamespace(options={"templates": {"path": "custom"}})
        view = self.make_view(config=cfg)
        self.assertEqual(view.parser.Parse("hello"), "custom")

    def test_sequential_requests_reuse_parser_and_templates(self):
        a = self.make_view()
        parser = a.parser
        parser.RegisterTag("name", "first")
        parser.RegisterTag("persistent", "global", persistent=True)
        self.assertEqual(parser.Parse("page"), "hello first")
        template = parser["page"]
        a.CloseRequestConnections()
        self.assertEqual(parser.requesttags, {})
        self.assertFalse(parser.dictoutput)
        b = self.make_view(noparse=True)
        self.assertIs(parser, b.parser)
        self.assertIs(template, b.parser["page"])
        self.assertEqual(b.parser.requesttags, {})
        b.parser.RegisterTag("name", "second")
        self.assertTrue(b.parser.dictoutput)
        self.assertEqual(b.parser.Parse("page")["replacements"]["[name]"], "second")
        self.assertEqual(b.parser.tags["persistent"], "global")
        b.CloseRequestConnections()
        self.assertFalse(parser.dictoutput)

    def test_parser_acquisition_clears_state_after_missing_cleanup(self):
        a = self.make_view(noparse=True)
        parser = a.parser
        parser.RegisterTag("secret", "private")
        # Simulate the prior request ending without a cleanup hook.
        b = self.make_view()
        self.assertIs(b.parser, parser)
        self.assertEqual(b.parser.requesttags, {})
        self.assertFalse(b.parser.dictoutput)
        b.CloseRequestConnections()

    def test_parser_cleanup_if_connection_close_raises(self):
        a = self.make_view(noparse=True)
        parser = a.parser
        parser.RegisterTag("secret", "private")

        def fail(request):
            raise RuntimeError("connection failure")

        a.connection.PostRequest = fail
        with self.assertRaises(RuntimeError):
            a.CloseRequestConnections()
        self.assertEqual(parser.requesttags, {})
        self.assertFalse(parser.dictoutput)
        self.assertIsNone(a._request_parser)

    def test_parser_configuration_once_per_root(self):
        calls = []

        def configure(view, parser):
            calls.append(parser)
            parser.RegisterFunction("twice", lambda x: x * 2)
            parser.SetEvalWhitelist(
                {"functions": {"allowed": lambda: True}}, append=True
            )

        self.cls._ConfigureParser = configure
        a = self.make_view()
        parser = a.parser
        self.assertEqual(parser.ParseString("[tag|twice]", tag="a"), "aa")
        a.CloseRequestConnections()
        b = self.make_view()
        self.assertIs(b.parser, parser)
        self.assertEqual(b.parser.ParseString("{{ if allowed() }}ok{{ endif }}"), "ok")
        self.assertEqual(len(calls), 1)
        b.CloseRequestConnections()

        other = self.root / "other"
        (other / "templates").mkdir(parents=True)
        c = self.make_view(root=other)
        self.assertIsNot(c.parser, parser)
        self.assertEqual(len(calls), 2)
        c.CloseRequestConnections()

    def test_sparse_reads_exact_current_template(self):
        view = self.make_view()
        text = "hello [name]"
        self.assertEqual(
            view.SparseTemplateProvider(
                templateparser.HashContent(text), "page"
            ).content,
            text,
        )
        self.assertEqual(view.SparseTemplateProvider("wrong", "page").httpcode, 404)
        self.assertEqual(
            view.SparseTemplateProvider("wrong", "../static/file.txt").httpcode, 404
        )
        source = self.root / "templates" / "page"
        source.write_text("changed")
        self.assertEqual(
            view.SparseTemplateProvider(
                templateparser.HashContent(text), "page"
            ).httpcode,
            404,
        )
        self.assertEqual(
            view.SparseTemplateProvider(
                templateparser.HashContent("changed"), "page"
            ).content,
            "changed",
        )
