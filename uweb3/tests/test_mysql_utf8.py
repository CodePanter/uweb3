"""SQLTalk MySQL contract tests with a simulated PyMySQL transport.

These test SQL generation and transaction control without a server or driver.
"""

import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

from pathlib import Path
from uweb3.libs.sqltalk import sqlresult

# Do not import optional web infrastructure for this driver-only suite.
pkg = types.ModuleType("uweb3")
pkg.__path__ = [str(Path(__file__).resolve().parents[2] / "uweb3")]
sys.modules["uweb3"] = pkg


class DriverError(Exception):
    pass


class FakeConnection:
    def __init__(self, **kw):
        self.kw = kw
        self.server_capabilities = 1
        self.encoding = "utf8"
        self.charset = kw.get("charset", "utf8")
        self.ping = Mock()
        self.commit = Mock()
        self.rollback = Mock()
        self.autocommit_mock = Mock()
        self.affected_rows = Mock(return_value=2)
        self.insert_id = Mock(return_value=0)
        self.escape = Mock(
            side_effect=lambda value, enc: (
                "'" + value.replace("'", "''") + "'"
                if isinstance(value, str)
                else "NULL"
                if value is None
                else str(value)
            )
        )

    def set_character_set(self, charset):
        self.charset = charset
        self.encoding = "cp1252" if charset == "latin1" else "utf8"

    def autocommit(self, value):
        self.autocommit_mock(value)


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.description = [("name",)]
        self.execute = Mock()
        self.fetchall = Mock(return_value=[])


def load_adapter():
    driver = types.ModuleType("pymysql")
    driver.connections = types.SimpleNamespace(Connection=FakeConnection)
    driver.cursors = types.SimpleNamespace(DictCursor=FakeCursor)
    driver.constants = types.SimpleNamespace(
        CLIENT=types.SimpleNamespace(TRANSACTIONS=1)
    )
    driver.converters = types.SimpleNamespace(conversions={})
    driver.err = types.SimpleNamespace(IntegrityError=DriverError)
    for error in (
        "DatabaseError",
        "DataError",
        "Error",
        "IntegrityError",
        "InterfaceError",
        "InternalError",
        "NotSupportedError",
        "OperationalError",
        "ProgrammingError",
        "Warning",
    ):
        setattr(driver, error, DriverError)
    with patch.dict(sys.modules, {"pymysql": driver}):
        module = importlib.import_module("uweb3.libs.sqltalk.mysql.connection")
    return module


class MySQLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adapter = load_adapter()

    def setUp(self):
        self.db = self.adapter.Connection(
            user="user", passwd="password", charset="utf8mb4", autocommit=False
        )
        self.cursor = self.adapter.cursor.Cursor(self.db)
        self.cursor._Execute = Mock(return_value=sqlresult.ResultSet(affected=2))

    def test_charset_passed_to_driver_and_decoder(self):
        db = self.adapter.Connection(user="user", passwd="password")
        self.assertEqual(db.kw["charset"], "utf8mb4")
        self.assertIs(db.kw["use_unicode"], True)
        self.assertEqual(db._GetCharacterSet(), "utf8mb4")
        self.assertEqual(db.string_decoder("Curaçao 🙂".encode()), "Curaçao 🙂")
        db._SetCharacterSet("latin1")
        self.assertEqual(db._GetCharacterSet(), "latin1")
        self.assertEqual(db.string_decoder("€".encode("cp1252")), "€")

    def test_explicit_charset_preserved(self):
        db = self.adapter.Connection(
            user="user", passwd="password", charset="latin1", use_unicode=False
        )
        self.assertEqual(db.kw["charset"], "latin1")
        self.assertIs(db.kw["use_unicode"], False)
        self.assertEqual(db._GetCharacterSet(), "latin1")

    def test_transaction_autocommit_and_nested_lock(self):
        with self.db:
            self.db.autocommit_mock.assert_called_once_with(False)
            with self.assertRaises(DriverError):
                self.db.__enter__()
        self.db.commit.assert_called_once()
        self.assertFalse(self.db.lock.locked())

    def test_begin_failure_releases_lock(self):
        self.db.ping.side_effect = DriverError("offline")
        with self.assertRaises(DriverError):
            self.db.__enter__()
        self.assertFalse(self.db.lock.locked())

    def test_commit_failure_releases_lock_and_rolls_back(self):
        self.db.commit.side_effect = DriverError("commit failed")
        with self.assertRaises(DriverError):
            with self.db:
                pass
        self.db.rollback.assert_called_once()
        self.assertFalse(self.db.lock.locked())

    def test_rollback_failure_releases_lock(self):
        self.db.rollback.side_effect = DriverError("rollback failed")
        with self.assertRaises(DriverError):
            with self.db:
                raise ValueError("abort")
        self.assertFalse(self.db.lock.locked())

    def test_insert_quotes_keys_and_aligns_rows(self):
        c = self.cursor
        c.Insert("table", {"n`ame": "O'Neil"})
        self.assertEqual(
            c._Execute.call_args.args[0], "INSERT INTO `table` SET `n``ame`='O''Neil'"
        )
        c.Insert("table", [{"a": 1, "b": 2}, {"b": 4, "a": 3}])
        self.assertEqual(
            c._Execute.call_args.args[0],
            "INSERT INTO `table` (`a`, `b`) VALUES (1, 2), (3, 4)",
        )
        with self.assertRaises(ValueError):
            c.Insert("table", [{"a": 1}, {"b": 2}])

    def test_update_raw_and_escaped(self):
        self.cursor.Update("t", {"a": "a'b"}, "ID=1")
        self.assertIn("`a`='a''b'", self.cursor._Execute.call_args.args[0])
        self.cursor.Update("t", {"a": "a+1"}, "ID=1", escape=False)
        self.assertIn("`a`=a+1", self.cursor._Execute.call_args.args[0])

    def test_totalcount_and_distinct(self):
        result = sqlresult.ResultSet(affected=1)
        count = sqlresult.ResultSet(fields=["count"], result=[(15,)])
        self.cursor._Execute.side_effect = [result, count]
        r = self.cursor.Select(
            "t", fields=[("name", "label")], distinct=True, limit=1, totalcount=True
        )
        self.assertEqual(r.affected, 15)
        query = self.cursor._Execute.call_args_list[0].args[0]
        self.assertIn("SQL_CALC_FOUND_ROWS", query)
        self.assertIn("DISTINCT `name` as `label`", query)
        self.assertEqual(
            self.cursor._Execute.call_args_list[1].args[0], "SELECT FOUND_ROWS()"
        )

    def test_empty_query_metadata_and_driver_encoding(self):
        c = FakeCursor(self.db)
        r = self.db.Query('SELECT "🙂" AS name', c)
        c.execute.assert_called_once_with('SELECT "🙂" AS name')
        self.assertEqual(r.fieldnames, ("name",))
        self.assertEqual(r.query, 'SELECT "🙂" AS name')

    def test_escaping_contract_and_legacy_shape(self):
        self.assertEqual(self.db.EscapeIdentifier("a.b"), "`a.b`")
        self.assertEqual(self.db.EscapeIdentifier("*"), "`*`")
        self.assertEqual(self.db.EscapeField("a.*"), "`a`.*")
        self.assertEqual(self.db.EscapeField(("a.b", "c.d")), "`a`.`b` as `c.d`")
        self.assertEqual(self.db.EscapeLiteral("a'b"), "'a''b'")
        self.assertEqual(self.db.EscapeSequence(["a'b", None]), ["'a''b'", "NULL"])
        self.assertEqual(
            self.db.EscapeValues({"a": ["b", (1, None)]}), {"a": ["'b'", ["1", "NULL"]]}
        )
        for value in ([], {"a": 1}, {1}, iter([1])):
            with self.assertRaises(TypeError):
                self.db.EscapeLiteral(value)
        with self.assertRaises(TypeError):
            self.db.EscapeSequence("abc")
        with self.assertRaises(TypeError):
            self.db.EscapeSequence([[1]])
        with self.assertRaises(ValueError):
            self.db.EscapeIdentifier("a\x00b")

    def test_like_pattern_is_escaped_before_driver_quoting(self):
        self.assertEqual(
            self.cursor.LikeCondition("product.name", "50%_!a'b", True, True),
            "`product`.`name` LIKE '%50!%!_!!a''b%' ESCAPE '!'",
        )
        self.db.escape.assert_called_with("%50!%!_!!a'b%", self.db.encoders)

    def test_atomic_mutation_keys(self):
        self.cursor.Insert("t", {"a.b": "x", "*": "y"})
        self.assertIn("`a.b`='x', `*`='y'", self.cursor._Execute.call_args.args[0])
        self.cursor.Update("t", {"a.b": "z"}, "ID=1")
        self.assertIn("`a.b`='z'", self.cursor._Execute.call_args.args[0])

    def test_multistatements_not_implicitly_enabled(self):
        self.assertNotIn("client_flag", self.db.kw)
        db = self.adapter.Connection(user="u", passwd="p", client_flag=123)
        self.assertEqual(db.kw["client_flag"], 123)


if __name__ == "__main__":
    unittest.main()
