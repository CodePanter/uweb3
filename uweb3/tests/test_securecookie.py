import base64
import datetime
import http.cookies
import json
import unittest
from unittest.mock import patch

from uweb3.model import SecureCookie


class Request:
    """Exercise the actual cookie-header representation without a WSGI server."""

    def __init__(self):
        self.headers = []

    def AddCookie(self, name, value, **attrs):
        if len(value.encode("utf-8")) >= 4096:
            raise ValueError("cookie too large")
        cookie = http.cookies.SimpleCookie({name: value})
        if "max_age" in attrs:
            attrs["max-age"] = attrs.pop("max_age")
        cookie[name].update(attrs)
        self.headers.append(cookie.output(header="").strip())


class Connection:
    debug = False

    def __init__(self, cookies=None, secret="application signing secret"):
        self.request = Request()
        self.cookies = dict(cookies or {})
        self.secret = secret

    def __iter__(self):
        return iter((self.request, self.cookies, self.secret))


class Session(SecureCookie):
    pass


class OtherSession(SecureCookie):
    pass


class ScopedSession(SecureCookie):
    COOKIE_ATTRIBUTES = {"path": "/account", "domain": "example.test", "max_age": 120}


class CookieTests(unittest.TestCase):
    def setUp(self):
        self.connection = Connection()

    def next_request(self, model=Session, secret="application signing secret"):
        return model(Connection(self.connection.cookies, secret))

    def test_roundtrip(self):
        data = {"user_id": 42, "text": 'a+b / = %27 ;, " 🐍'}
        cookie = Session.Create(self.connection, data)
        self.assertIsInstance(cookie, Session)
        self.assertIsNot(cookie, Session)
        self.assertEqual(cookie.Read(), data)
        self.assertTrue(self.next_request().valid)
        self.assertEqual(self.next_request().Read(), data)

    def test_falsy_values(self):
        for value in (None, "", False, 0, [], {}):
            with self.subTest(value=value):
                cookie = Session.Create(self.connection, value)
                self.assertTrue(cookie.valid)
                self.assertEqual(cookie.rawcookie, value)
                self.assertTrue(self.next_request().valid)
                cookie.Update("new")
                self.assertEqual(cookie.rawcookie, "new")

    def test_invalid_missing(self):
        cookie = Session(self.connection)
        self.assertFalse(cookie.valid)
        self.assertEqual(cookie.rawcookie, "")
        with self.assertRaises(ValueError):
            cookie.Update({"user_id": 1})

    def test_tampering(self):
        Session.Create(self.connection, {"user_id": 1})
        token = self.connection.cookies["session"]
        version, payload, signature = token.split(".")
        for bad in (
            version + "." + payload + "A." + signature,
            version
            + "."
            + payload
            + "."
            + ("f" if signature[0] != "f" else "0")
            + signature[1:],
            "v2." + payload + "." + signature,
            "bad",
            "é.é.é",
            "x" * 4096,
            None,
        ):
            with self.subTest(token=str(bad)[:70]):
                self.connection.cookies["session"] = bad
                self.assertFalse(self.next_request().valid)

    def test_wrong_secret(self):
        Session.Create(self.connection, {"user_id": 1})
        self.assertFalse(self.next_request(secret="different key").valid)

    def test_different_name(self):
        Session.Create(self.connection, {"user_id": 1})
        self.connection.cookies["otherSession"] = self.connection.cookies["session"]
        self.assertFalse(self.next_request(OtherSession).valid)

    def test_old_format_rejected(self):
        self.connection.cookies["session"] = "abcd+%7B%7D"
        self.assertFalse(self.next_request().valid)

    def test_no_class_request_state(self):
        first = Session.Create(self.connection, 1)
        second = Session.Create(Connection(), 2)
        self.assertEqual(first.rawcookie, 1)
        self.assertEqual(second.rawcookie, 2)
        for attr in ("connection", "request", "cookies", "cookie_salt", "_rawcookie"):
            self.assertNotIn(attr, Session.__dict__)

    def test_create_does_not_alias_input(self):
        data = {"user_id": 1}
        cookie = Session.Create(self.connection, data)
        data["user_id"] = 999
        self.assertEqual(cookie.rawcookie["user_id"], 1)

    def test_update_and_delete_visible_to_other_instances(self):
        first = Session.Create(self.connection, 1)
        second = Session(self.connection)
        self.assertEqual(second.rawcookie, 1)
        first.Update(2)
        self.assertEqual(second.rawcookie, 2)
        first.Delete()
        self.assertNotIn("session", self.connection.cookies)
        self.assertFalse(first.valid)
        self.assertFalse(second.valid)

    def test_default_attributes(self):
        Session.Create(self.connection, 1)
        header = self.connection.request.headers[-1]
        self.assertIn("Path=/", header)
        self.assertIn("Secure", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)

    def test_security_attributes_can_be_overridden(self):
        Session.Create(
            self.connection, 1, secure=False, httponly=False, samesite="Strict"
        )
        header = self.connection.request.headers[-1]
        self.assertNotIn("Secure", header)
        self.assertNotIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)

    def test_scope_and_delete_on_later_request(self):
        ScopedSession.Create(self.connection, 1)
        cookie = self.next_request(ScopedSession)
        cookie.Delete()
        header = cookie.request.headers[-1]
        self.assertIn("Path=/account", header)
        self.assertIn("Domain=example.test", header)
        self.assertIn("Max-Age=0", header)
        self.assertFalse(cookie.valid)

    def test_expiry_and_cache(self):
        with patch("uweb3.model.time.time", return_value=1000):
            cookie = Session.Create(self.connection, 1, max_age=10)
            self.assertTrue(cookie.valid)
        with patch("uweb3.model.time.time", return_value=1009):
            self.assertTrue(cookie.valid)
            self.assertTrue(self.next_request().valid)
        with patch("uweb3.model.time.time", return_value=1010):
            self.assertFalse(cookie.valid)
            self.assertFalse(self.next_request().valid)

    def test_update_does_not_extend_expiry(self):
        with patch("uweb3.model.time.time", return_value=1000):
            ScopedSession.Create(self.connection, 1)
        with patch("uweb3.model.time.time", return_value=1100):
            cookie = self.next_request(ScopedSession)
            cookie.Update(2)
            self.connection.cookies.update(cookie.cookies)
            self.assertTrue(cookie.valid)
        with patch("uweb3.model.time.time", return_value=1120):
            self.assertFalse(cookie.valid)
            self.assertFalse(self.next_request(ScopedSession).valid)

    def test_update_can_renew(self):
        with patch("uweb3.model.time.time", return_value=1000):
            cookie = Session.Create(self.connection, 1, max_age=10)
        with patch("uweb3.model.time.time", return_value=1005):
            cookie.Update(2, max_age=20)
        with patch("uweb3.model.time.time", return_value=1010):
            self.assertTrue(cookie.valid)
        with patch("uweb3.model.time.time", return_value=1025):
            self.assertFalse(cookie.valid)

    def test_explicit_expiry_overrides_class_lifetime(self):
        with patch("uweb3.model.time.time", return_value=1000):
            date = datetime.datetime.fromtimestamp(1005, datetime.timezone.utc)
            cookie = ScopedSession.Create(self.connection, 1, expires=date)
        with patch("uweb3.model.time.time", return_value=1005):
            self.assertFalse(cookie.valid)

    def test_explicit_max_age_alias(self):
        with patch("uweb3.model.time.time", return_value=1000):
            cookie = ScopedSession.Create(self.connection, 1, **{"max-age": 2})
        with patch("uweb3.model.time.time", return_value=1002):
            self.assertFalse(cookie.valid)

    def test_session_no_expiry(self):
        with patch("uweb3.model.time.time", return_value=1000):
            cookie = Session.Create(self.connection, 1)
        with patch("uweb3.model.time.time", return_value=1000000):
            self.assertTrue(cookie.valid)
            self.assertTrue(self.next_request().valid)

    def test_header_failure_does_not_modify_cookie(self):
        cookie = Session.Create(self.connection, 1)
        token = self.connection.cookies["session"]
        with patch.object(
            cookie.request, "AddCookie", side_effect=ValueError("failed")
        ):
            with self.assertRaises(ValueError):
                cookie.Update(2)
            with self.assertRaises(ValueError):
                cookie.Delete()
        self.assertEqual(self.connection.cookies["session"], token)
        self.assertEqual(cookie.rawcookie, 1)

    def test_oversized_and_non_json_values(self):
        with self.assertRaises(ValueError):
            Session.Create(self.connection, "x" * 5000)
        with self.assertRaises(ValueError):
            Session.Create(self.connection, float("nan"))
        with self.assertRaises(TypeError):
            Session.Create(self.connection, object())
        self.assertNotIn("session", self.connection.cookies)

    def test_verify_before_json_decode(self):
        Session.Create(self.connection, 1)
        self.connection.cookies["session"] += "x"
        with patch(
            "uweb3.model.json.loads",
            side_effect=AssertionError("decoded invalid signature"),
        ):
            self.assertFalse(self.next_request().valid)

    def test_empty_secret_rejected(self):
        with self.assertRaises(ValueError):
            Session(Connection(secret=""))

    def test_bytes_secret(self):
        cookie = Session.Create(Connection(secret=b"secret"), 1)
        self.assertEqual(cookie.rawcookie, 1)

    def test_payload_is_not_encrypted(self):
        Session.Create(self.connection, {"user_id": 42})
        payload = self.connection.cookies["session"].split(".")[1]
        envelope = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        self.assertEqual(envelope["data"]["user_id"], 42)


if __name__ == "__main__":
    unittest.main()
