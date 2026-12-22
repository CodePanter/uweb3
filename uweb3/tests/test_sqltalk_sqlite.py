"""Real SQLite database and uWeb3 model regression tests."""

import datetime
import importlib
from unittest.mock import patch
import sqlite3
import tempfile
import unittest
from pathlib import Path

from uweb3.libs.sqltalk import sqlite, sqlresult
from uweb3.libs.sqltalk.sqlite import converters
from uweb3 import model


class Product(model.Record):
    _TABLE = "product"
    _CONNECTOR = "sqlite"
    SEARCHABLE_COLUMNS = ["name"]


class Compound(model.Record):
    _TABLE = "compound"
    _CONNECTOR = "sqlite"
    _PRIMARY_KEY = ("a", "b")


class History(model.VersionedRecord):
    _TABLE = "history"
    _CONNECTOR = "sqlite"


class Page(model.Record, model.CachedPage):
    _TABLE = "page"
    _CONNECTOR = "sqlite"


class SQLiteTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite.Connect(":memory:", disable_log=True)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE product (ID INTEGER PRIMARY KEY, name TEXT, category TEXT)"
        )
        self.db.commit()

    def test_literal_roundtrip(self):
        with self.db as c:
            for value in (
                None,
                True,
                12,
                1.5,
                "a'b\\c",
                "🙂",
                "a\x00b",
                b"\x00\xff",
                "x' OR 1=1 --",
            ):
                literal = self.db.EscapeValues(value)
                self.assertEqual(c.Execute("SELECT " + literal)[0][0], value)
            self.assertEqual(self.db.EscapeValues(("a", 1)), ["'a'", "1"])
            self.assertEqual(self.db.EscapeValues({"a": "b"}), {"a": "'b'"})
            with self.assertRaises(ValueError):
                self.db.EscapeValues(float("inf"))

    def test_explicit_scalar_sequence_and_legacy_contracts(self):
        for value in (None, True, 12, 1.5, "a'b", b"\x00", "a\x00b"):
            with self.subTest(value=value):
                self.assertEqual(
                    self.db.execute(
                        "SELECT " + self.db.EscapeLiteral(value)
                    ).fetchone()[0],
                    value,
                )
        self.assertEqual(self.db.EscapeSequence(["a", 1, None]), ["'a'", "1", "NULL"])
        self.assertEqual(self.db.EscapeSequence([]), [])
        self.assertEqual(
            self.db.EscapeValues({"a": ["b", (1, None)]}), {"a": ["'b'", ["1", "NULL"]]}
        )
        for value in ([], (1,), {"a": 1}, {1}, iter([1])):
            with self.subTest(value=value), self.assertRaises(TypeError):
                self.db.EscapeLiteral(value)
        for value in ("abc", b"a", {"a": 1}, [[1]]):
            with self.subTest(value=value), self.assertRaises(TypeError):
                self.db.EscapeSequence(value)

    def test_atomic_identifier_and_qualified_field(self):
        self.assertEqual(self.db.EscapeIdentifier("a.b"), "`a.b`")
        self.assertEqual(self.db.EscapeIdentifier("*"), "`*`")
        self.assertEqual(self.db.EscapeIdentifier("a`b"), "`a``b`")
        self.assertEqual(self.db.EscapeField("a.b"), "`a`.`b`")
        self.assertEqual(self.db.EscapeField("a.*"), "`a`.*")
        self.assertEqual(self.db.EscapeField(("a.b", "c.d")), "`a`.`b` as `c.d`")
        for value in ("", "a\x00b"):
            with self.assertRaises(ValueError):
                self.db.EscapeIdentifier(value)
        with self.assertRaises(TypeError):
            self.db.EscapeIdentifier(1)

    def test_crud_atomic_column_names(self):
        with self.db as c:
            c.Execute(
                "CREATE TABLE odd (ID INTEGER PRIMARY KEY, `a.b` TEXT, `*` TEXT, `a``b` TEXT)"
            )
            c.Insert("odd", {"a.b": "a", "*": "b", "a`b": "c"})
            c.Update("odd", {"a.b": "new", "*": "new2", "a`b": "new3"}, "ID=1")
            self.assertEqual(
                dict(c.Select("odd")[0]),
                {"ID": 1, "a.b": "new", "*": "new2", "a`b": "new3"},
            )

    def test_like_literal_and_wildcard_placement(self):
        with self.db as c:
            value = "50%_!\\'x"
            c.Insert(
                "product",
                [
                    {"name": name}
                    for name in (
                        value,
                        "pre" + value + "post",
                        "50abc!\\'x",
                        value + "post",
                    )
                ],
            )
            for prefix, suffix, expected in (
                (False, False, (value,)),
                (True, False, (value,)),
                (False, True, (value, value + "post")),
                (True, True, (value, "pre" + value + "post", value + "post")),
            ):
                with self.subTest(prefix=prefix, suffix=suffix):
                    condition = c.LikeCondition("product.name", value, prefix, suffix)
                    self.assertEqual(
                        c.Select("product", conditions=condition, order=["ID"])["name"],
                        expected,
                    )
            for value in (None, 42):
                with self.assertRaises(TypeError):
                    self.db.EscapeLikePattern(value)
            with self.assertRaises(ValueError):
                self.db.EscapeLikePattern("a\x00b")

    def test_model_search_treats_wildcards_as_literals(self):
        for name in ("50%_!", "50xA!", "another"):
            Product.Create(self.db, {"name": name})
        for value in ("%", "_", "%_!"):
            self.assertEqual(
                [p["name"] for p in Product.List(self.db, search=value)], ["50%_!"]
            )

    def test_crud_results(self):
        with self.db as c:
            r = c.Insert("product", {"name": "O'Neil"})
            self.assertEqual((r.affected, r.insertid, r.fieldnames), (1, 1, ()))
            self.assertEqual(c.Update("product", {"name": "new"}, "ID=1").affected, 1)
            self.assertEqual(c.Select("product", fields="product.*")[0]["name"], "new")
            self.assertEqual(c.Delete("product", "ID=1").affected, 1)
            r = c.Select("product")
            self.assertEqual(
                (r.affected, r.fieldnames), (0, ("ID", "name", "category"))
            )

    def test_bulk_order_and_validation(self):
        with self.db as c:
            r = c.Insert(
                "product",
                [{"name": "a", "category": "x"}, {"category": "y", "name": "b"}],
            )
            self.assertEqual(r.affected, 2)
            self.assertEqual(c.Select("product", order=["ID"])["name"], ("a", "b"))
            with self.assertRaises(ValueError):
                c.Insert("product", [{"name": "c"}, {"category": "z"}])
            self.assertEqual(c.Select("product").affected, 2)

    def test_raw_native_and_expression_values(self):
        with self.db as c:
            c.Execute("INSERT INTO product (name) VALUES (:name)", {"name": "one"})
            c.Insert("product", {"name": "upper('two')"}, escape=False)
            c.Update("product", {"name": "upper(name)"}, "ID=1", escape=False)
            self.assertEqual(
                c.Select("product", fields=["name"], order=["ID"])["name"],
                ("ONE", "TWO"),
            )

    def test_distinct_group_and_count_empty_page(self):
        with self.db as c:
            c.Insert(
                "product",
                [
                    {"name": n, "category": g}
                    for n, g in [("a", "x"), ("b", "x"), ("c", "y")]
                ],
            )
            r = c.Select(
                "product", fields="category", distinct=True, limit=1, totalcount=True
            )
            self.assertEqual((len(r), r.affected), (1, 2))
            r = c.Select(
                "product",
                fields=["category", "COUNT(*) AS n"],
                escape=False,
                group="category",
                limit=1,
                offset=10,
                totalcount=True,
            )
            self.assertEqual(
                (len(r), r.affected, r.fieldnames), (0, 2, ("category", "n"))
            )
            r = c.Select("product", fields=[("name", "label")], order=["ID"])
            self.assertEqual(r["label"], ("a", "b", "c"))

    def test_count_savepoint_does_not_commit_outer_transaction(self):
        with self.assertRaises(RuntimeError):
            with self.db as c:
                c.Insert("product", {"name": "pending"})
                self.assertEqual(
                    c.Select("product", limit=1, totalcount=True).affected, 1
                )
                raise RuntimeError("abort")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM product").fetchone()[0], 0
        )

    def test_limited_mutation_and_shadow(self):
        self.db.execute("DROP TABLE product")
        self.db.execute(
            "CREATE TABLE product (ID INTEGER PRIMARY KEY, name TEXT, rowid INTEGER DEFAULT 7)"
        )
        with self.db as c:
            c.Insert("product", [{"name": "a"}, {"name": "b"}, {"name": "c"}])
            self.assertEqual(
                c.Update(
                    "product", {"name": "B"}, "1", order=["ID"], limit=1, offset=1
                ).affected,
                1,
            )
            self.assertEqual(
                c.Delete("product", "1", order=[("ID", True)], limit=1).affected, 1
            )
            self.assertEqual(c.Select("product", order=["ID"])["name"], ("a", "B"))
            with self.assertRaises(ValueError):
                c.Delete("product", "1", limit=-1)

    def test_deferred_commit_failure_rolls_back(self):
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute(
            "CREATE TABLE child (parent_id INTEGER REFERENCES product(ID) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.db as c:
                c.Insert("child", {"parent_id": 999})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM child").fetchone()[0], 0)
        self.assertFalse(self.db.in_transaction)

    def test_without_rowid_mutation_not_silently_broadened(self):
        self.db.execute("CREATE TABLE norow (key TEXT PRIMARY KEY) WITHOUT ROWID")
        with self.db as c:
            c.Insert("norow", [{"key": "a"}, {"key": "b"}])
            with self.assertRaises(sqlite3.OperationalError):
                c.Delete("norow", "1", limit=1)
            self.assertEqual(c.Select("norow").affected, 2)

    def test_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.db as c:
                c.Insert("product", {"name": "rollback"})
                raise RuntimeError("abort")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM product").fetchone()[0], 0
        )

    def test_model_crud_search(self):
        p = Product.Create(self.db, {"name": "O'Neil"})
        Product.Create(self.db, {"name": "Other"})
        self.assertEqual(Product.FromPrimary(self.db, p.key)["name"], "O'Neil")
        count, item = list(
            Product.List(
                self.db, search="O'Neil", limit=1, yield_unlimited_total_first=True
            )
        )
        self.assertEqual((count, item.key), (1, p.key))
        self.assertEqual(list(Product.List(self.db, search="x' OR 1=1 --")), [])
        p["name"] = "updated"
        p.Save()
        self.assertEqual(Product.FromPrimary(self.db, p.key)["name"], "updated")
        Product.DeletePrimary(self.db, p.key)
        self.assertEqual(len(list(Product.List(self.db))), 1)

    def test_compound_string_key(self):
        self.db.execute(
            "CREATE TABLE compound (a TEXT, b INTEGER, name TEXT, PRIMARY KEY(a,b))"
        )
        p = Compound.Create(self.db, {"a": "a'b", "b": 1, "name": "abc"})
        self.assertEqual(Compound.FromPrimary(self.db, ("a'b", 1))["name"], "abc")
        p["name"] = "updated"
        p.Save()
        self.assertEqual(Compound.FromPrimary(self.db, ("a'b", 1))["name"], "updated")

    def test_versioned_pagination(self):
        self.db.execute(
            "CREATE TABLE history (ID INTEGER PRIMARY KEY, historyID INTEGER, name TEXT)"
        )
        with self.db as c:
            c.Insert(
                "history",
                [
                    {"historyID": 1, "name": "old"},
                    {"historyID": 1, "name": "new"},
                    {"historyID": 2, "name": "other"},
                ],
            )
        results = list(
            History.List(
                self.db, order=["historyID"], limit=1, yield_unlimited_total_first=True
            )
        )
        self.assertEqual((results[0], results[1]["name"]), (2, "new"))
        self.assertEqual(
            list(
                History.List(
                    self.db, limit=1, offset=20, yield_unlimited_total_first=True
                )
            ),
            [2],
        )
        self.assertEqual(
            list(History.List(self.db, yield_unlimited_total_first=True))[0], 2
        )

    def test_dates_and_cache(self):
        self.db.execute(
            "CREATE TABLE page (ID INTEGER PRIMARY KEY, created TIMESTAMP, "
            "d DATE, data TEXT, creating TIMESTAMP, name TEXT, modulename TEXT, "
            "args TEXT, kwargs TEXT)"
        )
        now = datetime.datetime.now(datetime.timezone.utc)
        with self.db as c:
            for created in (now - datetime.timedelta(seconds=100), now):
                c.Insert(
                    "page",
                    {
                        "created": created,
                        "d": now.date(),
                        "data": "ok",
                        "name": "page",
                        "modulename": "module",
                        "args": "[]",
                        "kwargs": "{}",
                    },
                )
            row = c.Select("page", order=[("ID", True)], limit=1)[0]
            self.assertEqual(row["d"], now.date())
            self.assertLess(abs((row["created"] - now).total_seconds()), 0.001)
            self.assertEqual(
                converters.ConvertTimestamp(b"2020-01-01T12:00:00+02:00").hour, 10
            )
        Page.Clean(self.db, maxage=30)
        self.assertEqual(
            Page.FromSignature(self.db, 30, "page", "module", "[]", "{}")["data"], "ok"
        )
        self.assertEqual(len(list(Page.List(self.db))), 1)

    def test_framework_connector_with_actual_adapter(self):
        from uweb3 import connectors

        class Connector:
            @classmethod
            def Name(cls):
                return "sqlite"

        with patch.object(connectors, "Connector", Connector, create=True):
            module = importlib.import_module("uweb3.connectors.Sqlite")
        connector = module.Sqlite(None, {"sqlite": {"database": ":memory:"}}, None)
        self.addCleanup(connector.Disconnect)
        conn = connector.connection
        conn.execute("CREATE TABLE t (ID INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO t VALUES (1)")
        connector.Rollback()
        self.assertEqual(conn.execute("SELECT * FROM t").fetchall(), [])
        self.assertTrue(connector.PERSISTENT)
        connector.Disconnect()
        connector.Disconnect()

    def test_threaded_connection(self):
        conn = sqlite.ThreadConnect(":memory:", disable_log=True)
        self.addCleanup(conn.close)
        with conn as c:
            c.Execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
            c.Insert("t", {"name": "test"})
            self.assertEqual(c.Select("t", limit=1, totalcount=True).affected, 1)
        with self.assertRaises(RuntimeError):
            with conn as c:
                c.Insert("t", {"name": "rollback"})
                raise RuntimeError("abort")
        with conn as c:
            self.assertEqual(c.Select("t")["name"], ("test",))
        conn.close()
        conn.close()
        self.assertFalse(conn.is_alive())
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_manual_commit_visibility_for_both_connection_types(self):
        for factory in (sqlite.Connect, sqlite.ThreadConnect):
            with (
                self.subTest(factory=factory.__name__),
                tempfile.TemporaryDirectory() as d,
            ):
                path = str(Path(d) / "test.db")
                first = factory(path, disable_log=True)
                second = sqlite.Connect(path, disable_log=True)
                try:
                    with first as cursor:
                        cursor.Execute(
                            "CREATE TABLE product (ID INTEGER PRIMARY KEY, name TEXT)"
                        )
                    Product.autocommit(first, False)
                    item = Product.Create(first, {"name": "Curaçao"})
                    self.assertEqual(
                        Product.FromPrimary(first, item.key)["name"], "Curaçao"
                    )
                    with self.assertRaises(model.NotExistError):
                        Product.FromPrimary(second, item.key)
                    Product.commit(first)
                    self.assertEqual(
                        Product.FromPrimary(second, item.key)["name"], "Curaçao"
                    )
                    pending = Product.Create(first, {"name": "rollback"})
                    Product.rollback(first)
                    with self.assertRaises(model.NotExistError):
                        Product.FromPrimary(second, pending.key)
                finally:
                    second.close()
                    first.close()

    def test_threaded_startup_failure(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(sqlite3.OperationalError):
                sqlite.ThreadConnect(str(Path(d) / "missing" / "db.sqlite"))


class ResultTests(unittest.TestCase):
    def test_metadata_and_mutation(self):
        r = sqlresult.ResultSet(fields=["a", "b"], result=[{"b": 2, "a": 1}])
        self.assertEqual(r["a"], (1,))
        self.assertEqual(dict(next(r.FilterRowsByFields("b"))), {"b": 2})
        self.assertEqual(r.PopField("a"), [1])
        self.assertEqual(r.fieldnames, ("b",))
        self.assertEqual(r[0][0], 2)
        self.assertEqual(r.PopRow(0)["b"], 2)
        self.assertFalse(r)
        self.assertEqual(r.fieldnames, ("b",))


if __name__ == "__main__":
    unittest.main()
