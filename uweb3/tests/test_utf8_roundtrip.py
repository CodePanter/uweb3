"""Run directly from the project root: python tests/utf8_roundtrip.py.

Uses the real WSGI request handler, router, template parser and SQLite record
model; only optional PageMaker infrastructure is stubbed.
"""

import html
import http.client
import logging
from pathlib import Path
import re
import threading
import unittest
from wsgiref.simple_server import make_server

import uweb3 as framework
from uweb3 import model, request, templateparser
from uweb3.libs.sqltalk import sqlite
from uweb3.libs.safestring import URLpathsegmentsafestring

ROOT = Path(__file__).resolve().parents[2]


class Country(model.Record):
    _TABLE = "country"
    _CONNECTOR = "sqlite"

    @classmethod
    def FromName(cls, db, name):
        return next(cls.List(db, conditions="name=" + db.EscapeLiteral(name)))


class UTF8Tests(unittest.TestCase):
    def test_wsgi_model_template_link_roundtrip(self):
        values = [
            "Curaçao",
            "東京",
            "👩‍💻",
            "Cafe\u0301",
            "Café",
            "Sint Maarten",
            "A+B",
            "100%",
            "%2F",
            "a?b#c&d",
            "CuraÃ§ao",
            "a'b\"c",
        ]
        db = sqlite.Connect(":memory:", disable_log=True, check_same_thread=False)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE country (ID INTEGER PRIMARY KEY, name TEXT)")
        db.commit()
        for value in values:
            Country.Create(db, {"name": value})
        records = list(Country.List(db, order=["ID"]))
        self.assertEqual([r["name"] for r in records], values)
        parser = templateparser.Parser()

        class Page:
            @classmethod
            def LoadModules(cls):
                return []

            def __init__(self, req, **kwargs):
                self.req = req

            def _PostInit(self):
                pass

            def _EndParserRequest(self):
                pass

            def CloseRequestConnections(self):
                pass

            def InternalServerError(self, typ, value, tb):
                raise value.with_traceback(tb)

            def Find(self, name):
                record = Country.FromName(db, name)
                return framework.Response(
                    content=str(record.key) + ":" + record["name"],
                    content_type="text/plain",
                )

        app = object.__new__(framework.uWeb)
        app._accesslogger = app._errorlogger = logging.getLogger("utf8-test")
        app.config = None
        app.executing_path = str(ROOT)
        app.router = framework.Router(Page).router([(r"/country/([^/]+)", "Find")])
        app.encoders = {"text/plain": str, "default": str}
        app._logrequest = app._logerror = lambda *args: None

        # A real HTTP request traverses the standard-library WSGI adapter.
        with make_server("127.0.0.1", 0, app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for record in records:
                    with self.subTest(name=record["name"]):
                        page = parser.ParseString(
                            '<a href="/country/[name|urlpath]">[name]</a>',
                            name=record["name"],
                        )
                        url = html.unescape(re.search(r'href="([^"]+)"', str(page))[1])
                        connection = http.client.HTTPConnection(
                            "127.0.0.1", server.server_port
                        )
                        try:
                            connection.request("GET", url)
                            response = connection.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertEqual(
                                response.read().decode("utf-8"),
                                str(record.key) + ":" + record["name"],
                            )
                        finally:
                            connection.close()
                for url in ("/country/%FF", "/country/%00", "/country/%0A"):
                    connection = http.client.HTTPConnection(
                        "127.0.0.1", server.server_port
                    )
                    try:
                        connection.request("GET", url)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 400)
                        response.read()
                    finally:
                        connection.close()
            finally:
                server.shutdown()
                thread.join()

    def test_wsgi_decode_exactly_once(self):
        self.assertEqual(request.DecodeWSGIPath("/CuraÃ§ao"), "/Curaçao")
        self.assertEqual(request.DecodeWSGIPath("/%2F"), "/%2F")
        self.assertEqual(request.DecodeWSGIPath("/a+b"), "/a+b")
        self.assertEqual(request.DecodeWSGIPath(""), "")
        for invalid in ("/\xff", "/\x00", "/\r", "/\x7f"):
            with (
                self.subTest(invalid=invalid),
                self.assertRaises(request.InvalidPathError),
            ):
                request.DecodeWSGIPath(invalid)

    def test_path_vs_query_encoding(self):
        parser = templateparser.Parser()
        value = "Curaçao + %"
        self.assertEqual(
            parser.ParseString("[v|urlpath]", v=value), "Cura%C3%A7ao%20%2B%20%25"
        )
        self.assertEqual(parser.ParseString("[v|url]", v=value), "Cura%C3%A7ao+%2B+%25")
        encoded = URLpathsegmentsafestring(value, unsafe=True)
        self.assertEqual(encoded.unescape(encoded), value)


if __name__ == "__main__":
    unittest.main()
