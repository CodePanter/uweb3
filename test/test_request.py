#!/usr/bin/python3
"""Tests for the request module."""

# Method could be a function
# pylint: disable-msg=R0201

# Too many public methods
# pylint: disable-msg=R0904

# Standard modules
try:
    import cStringIO as stringIO
except ImportError:
    import io as stringIO

import unittest
import urllib

# Unittest target
from uweb3 import request


class IndexedFieldStorageTest(unittest.TestCase):
    """Comprehensive testing of the IndexedFieldStorage object."""

    def CreateFieldStorage(self, data):
        """Returns an IndexedFieldStorage object constructed from the given data."""
        return request.IndexedFieldStorage(
            stringIO.StringIO(data), environ={"REQUEST_METHOD": "POST"}
        )

    def testEmptyStorage(self):
        """An empty IndexedFieldStorage is empty and is boolean False"""
        ifs = self.CreateFieldStorage("")
        self.assertFalse(ifs)

    def testBasicStorage(self):
        """A basic IndexedFieldStorage has the proper key + value pair"""
        ifs = self.CreateFieldStorage("key=value")
        self.assertEqual(ifs.getfirst("key"), "value")
        self.assertEqual(ifs.getlist("key"), ["value"])

    def testMissingKey(self):
        """getfirst / getlist for missing keys return proper defaults"""
        ifs = self.CreateFieldStorage("")
        self.assertEqual(ifs.getfirst("missing"), None)
        self.assertEqual(ifs.getfirst("missing", "signal"), "signal")
        self.assertEqual(ifs.getlist("missing"), [])
        # getlist has no default argument

    def testMultipleKeyOrder(self):
        """getlist returns keys in the order they were given to the FieldStorage"""
        args = ["1", "3", "2"]
        ifs = self.CreateFieldStorage("arg=1&arg=3&arg=2")
        self.assertEqual(ifs.getlist("arg"), args)

    def testUrlEncoding(self):
        """IndexedFieldStorage can handle utf-8 encoded forms"""
        string = "We ♥ Unicode"
        try:
            data = urllib.urlencode({"q": string})
        except AttributeError:
            data = urllib.parse.urlencode({"q": string})
        ifs = self.CreateFieldStorage(data)
        self.assertEqual(ifs.getfirst("q"), string)

    def testDictionaryFunctionality(self):
        """The indexing of IndexedFieldStorage allows dict-like assignment"""
        data = "d[name]=Arthur&d[type]=King"
        ifs = self.CreateFieldStorage(data)
        self.assertEqual(ifs.getfirst("d"), {"name": "Arthur", "type": "King"})

    def testDictionaryAndMultipleValues(self):
        """Dictionaries and regular values can be combined; dict is item no. #1"""
        data = "d=third&d[first]=1&d[second]=2&d=fourth"
        ifs = self.CreateFieldStorage(data)
        form_data = ifs.getlist("d")
        self.assertEqual(form_data[0], {"first": "1", "second": "2"})
        self.assertEqual(form_data[1], "third")
        self.assertEqual(form_data[2], "fourth")

    def testFieldAccessCompatibility(self):
        fields = self.CreateFieldStorage("a=1&b=2&b=3&group[key]=yes")
        self.assertEqual(len(fields), 3)
        self.assertEqual(set(fields.keys()), {"a", "b", "group"})
        self.assertIn("a", fields)
        self.assertNotIn("missing", fields)
        self.assertEqual(fields["a"].name, "a")
        self.assertEqual(fields["a"].value, "1")
        self.assertEqual([field.value for field in fields["b"]], ["2", "3"])
        self.assertEqual(fields.getvalue("a"), "1")
        self.assertEqual(fields.getvalue("b"), ["2", "3"])
        self.assertEqual(fields.getvalue("missing", "default"), "default")
        with self.assertRaises(KeyError):
            fields["missing"]
        self.assertEqual(
            dict(fields.items()),
            {"a": ["1"], "b": ["2", "3"], "group": [{"key": "yes"}]},
        )
        self.assertEqual(
            fields.__dict__, {"a": "1", "b": ["2", "3"], "group": {"key": "yes"}}
        )

    def testBlankAndDuplicateIndexedFields(self):
        fields = self.CreateFieldStorage("blank=&flag&group[key]=a&group[key]=b")
        self.assertNotIn("blank", fields)
        self.assertNotIn("flag", fields)
        self.assertEqual(fields.getfirst("group"), {"key": "b"})
        fields = request.IndexedFieldStorage("blank=&flag", keep_blank_values=True)
        self.assertEqual(fields.getfirst("blank"), "")
        self.assertEqual(fields.getfirst("flag"), "")

    def testBytesAndUnicodeForms(self):
        for body in (
            "value=Curaçao+%26+%F0%9F%90%8D",
            b"value=Cura%C3%A7ao+%26+%F0%9F%90%8D",
        ):
            self.assertEqual(
                request.IndexedFieldStorage(body).getfirst("value"), "Curaçao & 🐍"
            )

    def testNoImplicitInputOrQueryString(self):
        fields = request.IndexedFieldStorage(
            environ={"REQUEST_METHOD": "GET", "QUERY_STRING": "secret=query"}
        )
        self.assertFalse(fields)
        fields = request.IndexedFieldStorage(
            stringIO.StringIO("a=x&b=y"),
            environ={"CONTENT_LENGTH": "3", "QUERY_STRING": "a=query"},
        )
        self.assertEqual(fields.__dict__, {"a": "x"})

    def testAnonymousIndexedFields(self):
        fields = self.CreateFieldStorage("user[]=a&user[]=b&user=c")
        self.assertEqual(fields.getlist("user"), ["a", "b", "c"])
        self.assertEqual(fields.__dict__, {"user": ["a", "b", "c"]})

    def testMixedNamedAndAnonymousIndexedFields(self):
        fields = self.CreateFieldStorage("user[]=a&user[1]=x&user[]=b&user[2]=y&user=c")
        expected = [{"1": "x", "2": "y"}, "a", "b", "c"]
        self.assertEqual(fields.getlist("user"), expected)
        self.assertEqual(fields.getfirst("user"), expected[0])
        self.assertEqual(fields.__dict__, {"user": expected})

    def testAnonymousAndNamedFieldPairs(self):
        fields = request.IndexedFieldStorage.FromPairs(
            [("user[]", "a+b"), ("user[1]", "x&y"), ("user[]", "c=d")]
        )
        self.assertEqual(fields.getlist("user"), [{"1": "x&y"}, "a+b", "c=d"])

    def testLongUnbalancedBracketField(self):
        name = "x]" + "[" * 100000
        fields = request.IndexedFieldStorage.FromPairs([(name, "value")])
        self.assertEqual(fields.getfirst(name), "value")

    def testParserControls(self):
        with self.assertRaises(ValueError):
            request.IndexedFieldStorage("a=1&b=2", max_num_fields=1)
        with self.assertRaises(ValueError):
            request.IndexedFieldStorage("missingequals", strict_parsing=True)

    def testDecodedPairsAreNotReparsed(self):
        fields = request.IndexedFieldStorage.FromPairs(
            [("name", "Curaçao & a=b + %26"), ("group[key]", "a+b"), ("empty", "")]
        )
        self.assertEqual(
            fields.__dict__, {"name": "Curaçao & a=b + %26", "group": {"key": "a+b"}}
        )


class FormRequestTest(unittest.TestCase):
    def MakeRequest(self, method, content_type, payload):
        return request.Request(
            {
                "REQUEST_METHOD": method,
                "QUERY_STRING": "name=query",
                "CONTENT_TYPE": content_type,
                "CONTENT_LENGTH": str(len(payload)),
                "wsgi.input": stringIO.BytesIO(payload),
            },
            None,
            None,
        )

    def testFormMethodsAndQuerySeparation(self):
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                req = self.MakeRequest(
                    method,
                    "application/x-www-form-urlencoded",
                    b"name=body&name=second&group%5Bkey%5D=Cura%C3%A7ao",
                )
                self.assertEqual(req.vars["get"].getfirst("name"), "query")
                self.assertEqual(
                    req.vars[method.lower()].getlist("name"), ["body", "second"]
                )
                self.assertEqual(
                    req.vars[method.lower()].getfirst("group"), {"key": "Curaçao"}
                )

    def testMultipartFieldsAreNotUrlDecoded(self):
        body = (
            b'--boundary\r\nContent-Disposition: form-data; name="name"\r\n'
            b"\r\na+b&x=y%26\r\n--boundary--\r\n"
        )
        req = self.MakeRequest("POST", "multipart/form-data; boundary=boundary", body)
        self.assertEqual(req.vars["post"].__dict__, {"name": "a+b&x=y%26"})
        self.assertEqual(req.vars["get"].getfirst("name"), "query")

    def testJsonStillParsedSeparately(self):
        req = self.MakeRequest("POST", "application/json", b'{"value": ["a", "b"]}')
        self.assertEqual(req.vars["post"], {"value": ["a", "b"]})


if __name__ == "__main__":
    unittest.main(testRunner=unittest.TextTestRunner(verbosity=2))
