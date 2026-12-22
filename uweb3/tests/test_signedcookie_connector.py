"""Tests for SignedCookie independent of the other database connector modules."""

import base64
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uweb3.model import SettingsManager, SecureCookie

from uweb3.connectors.SignedCookie import SignedCookie


class Request:
    def __init__(self, cookies=None):
        self.vars = {"cookie": dict(cookies or {})}
        self.headers = []

    def AddCookie(self, name, value, **attrs):
        self.headers.append((name, value, attrs))


class Session(SecureCookie):
    pass


def provision(filename, barrier, result):
    try:
        config = SettingsManager(filename)
        barrier.wait(timeout=10)
        connector = SignedCookie(config, config.options, Request())
        result.put(("ok", connector.secure_cookie_secret))
    except Exception as error:
        result.put(("error", type(error).__name__))


class SignedCookieConnectorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.filename = Path(self.directory.name) / "config.ini"
        self.config = SettingsManager(self.filename)

    def connector(self, request=None):
        return SignedCookie(self.config, self.config.options, request or Request())

    def test_manual_transaction_using_connection_manager(self):
        from uweb3.connections import ConnectionManager

        request = Request()
        manager = ConnectionManager(
            None, {"signedCookie": {"secret": "configured"}}, False
        )
        manager.BeginRequest(request)
        Session.autocommit(manager, False)
        cookie = Session.Create(manager, {"user_id": 1})
        self.assertEqual(cookie.Read(), {"user_id": 1})
        self.assertEqual(request.headers, [])
        Session.rollback(manager)
        self.assertFalse(cookie.valid)
        Session.Create(manager, {"user_id": 2})
        Session.commit(manager)
        self.assertEqual(len(request.headers), 1)
        cookie = Session(manager)
        cookie.Delete()
        self.assertFalse(cookie.valid)
        Session.rollback(manager)
        self.assertEqual(cookie.Read(), {"user_id": 2})
        cookie.Delete()
        manager.PostRequest(request)
        self.assertEqual(len(request.headers), 1)
        self.assertEqual(request.vars["cookie"]["session"], request.headers[0][1])

    def test_provision_and_persist(self):
        first = self.connector()
        second = SignedCookie(SettingsManager(self.filename), {}, Request())
        self.assertEqual(first.secure_cookie_secret, second.secure_cookie_secret)
        self.assertEqual(
            self.config.options["signedCookie"]["secret"], first.secure_cookie_secret
        )
        self.assertEqual(len(base64.b64decode(first.secure_cookie_secret)), 128)

    def test_existing_secret_never_replaced(self):
        self.config.Create("signedCookie", "secret", "existing-key")
        with patch.object(SignedCookie, "GenerateNewKey", side_effect=AssertionError):
            self.assertEqual(self.connector().secure_cookie_secret, "existing-key")

    def test_detect_rotation(self):
        first = self.connector()
        first_key = first.secure_cookie_secret
        external = SettingsManager(self.filename)
        external.Update("signedCookie", "secret", "rotated-key")
        second = self.connector()
        self.assertEqual(second.secure_cookie_secret, "rotated-key")
        self.assertEqual(first.secure_cookie_secret, first_key)

    def test_empty_configured_secret_not_overwritten(self):
        self.config.Create("signedCookie", "secret", "")
        with self.assertRaises(ValueError):
            self.connector()
        self.assertEqual(self.config.options["signedCookie"]["secret"], "")

    def test_no_settings_manager(self):
        request = Request()
        connector = SignedCookie(
            None, {"signedCookie": {"secret": "configured"}}, request
        )
        self.assertEqual(
            tuple(connector.connection), (request, request.vars["cookie"], "configured")
        )
        with self.assertRaises(ValueError):
            SignedCookie(None, {}, request)

    def test_persistence_failure(self):
        with patch.object(self.config, "Create", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.connector()
        self.assertNotIn("secret", self.config.options.get("signedCookie", {}))

    def test_request_isolation_and_disconnect(self):
        a, b = Request(), Request()
        first = self.connector(a)
        second = self.connector(b)
        self.assertIs(first.connection[0], a)
        self.assertIs(second.connection[0], b)
        self.assertIsNot(first.connection[1], second.connection[1])
        first.connection[1]["session"] = "example"
        first.Disconnect()
        first.Disconnect()
        self.assertFalse(hasattr(first, "connection"))
        self.assertFalse(hasattr(first, "secure_cookie_secret"))
        self.assertEqual(a.vars["cookie"], {"session": "example"})
        self.assertEqual(b.vars["cookie"], {})

    def test_model_roundtrip_and_rotation(self):
        a = self.connector()
        Session.Create(a.connection, {"user_id": 42})
        b = self.connector(Request(a.connection[1]))
        self.assertEqual(Session(b.connection).Read(), {"user_id": 42})
        self.config.Update("signedCookie", "secret", "rotated-key")
        c = self.connector(Request(a.connection[1]))
        self.assertFalse(Session(c.connection).valid)

    def test_world_readable_settings_warn_on_provision(self):
        os.chmod(self.filename, 0o644)
        with self.assertWarns(RuntimeWarning):
            self.connector()
        self.assertEqual(self.filename.stat().st_mode & 0o777, 0o644)

    def test_new_key_minimum(self):
        self.assertEqual(len(base64.b64decode(SignedCookie.GenerateNewKey(32))), 32)
        with self.assertRaises(ValueError):
            SignedCookie.GenerateNewKey(0)

    @unittest.skipUnless(os.name == "posix", "POSIX file locking required")
    def test_concurrent_provisioning(self):
        context = multiprocessing.get_context("spawn")
        barrier = context.Barrier(6)
        result = context.Queue()
        workers = [
            context.Process(target=provision, args=(self.filename, barrier, result))
            for _ in range(6)
        ]
        try:
            for worker in workers:
                worker.start()
            results = [result.get(timeout=15) for _ in workers]
            for worker in workers:
                worker.join(timeout=10)
            self.assertTrue(all(worker.exitcode == 0 for worker in workers))
            self.assertTrue(all(status == "ok" for status, value in results))
            keys = {value for status, value in results}
            self.assertEqual(len(keys), 1)
            self.config.Read()
            self.assertEqual(keys, {self.config.options["signedCookie"]["secret"]})
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                worker.join()
            result.close()
            result.join_thread()


if __name__ == "__main__":
    unittest.main()
