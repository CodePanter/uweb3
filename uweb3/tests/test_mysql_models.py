"""Contract tests with a simulated SQLTalk cursor; no live database required."""

import copy
import importlib.util
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
import warnings
from uweb3.libs.sqltalk.escaping import Escaping, ValidateLiteral

ROOT = Path(__file__).resolve().parents[2]
# Isolate the framework modules from optional database/web dependencies.
pkg = types.ModuleType("uweb3")
pkg.__path__ = [str(ROOT / "uweb3")]
connectors = types.ModuleType("uweb3.connectors")
connectors.__path__ = [str(ROOT / "uweb3" / "connectors")]
libs = types.ModuleType("uweb3.libs")
sqltalk = types.ModuleType("uweb3.libs.sqltalk")


class Connector:
    PERSISTENT = True

    @classmethod
    def Name(cls):
        return cls.__name__[0].lower() + cls.__name__[1:]


connectors.Connector = Connector
with patch.dict(
    sys.modules,
    {
        "uweb3": pkg,
        "uweb3.connectors": connectors,
        "uweb3.libs": libs,
        "uweb3.libs.sqltalk": sqltalk,
    },
):
    from uweb3 import model
    from uweb3.connectors.Mysql import Mysql


class OperationalError(Exception):
    pass


class Rows(list):
    affected = 0


class Connection(Escaping):
    OperationalError = OperationalError

    def __init__(self):
        self.calls = []
        self.rows = {}
        self.next_id = 100
        self.error = None
        self.closed = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def EscapeLiteral(self, value):
        ValidateLiteral(value)
        self.calls.append(("escape", value))
        if value is None:
            return "NULL"
        if isinstance(value, int):
            return str(value)
        return "'" + str(value).replace("'", "''") + "'"

    def Insert(self, **kw):
        if self.error:
            raise self.error
        self.calls.append(("insert", copy.deepcopy(kw)))
        self.next_id += 1
        return types.SimpleNamespace(insertid=self.next_id)

    def Update(self, **kw):
        if self.error:
            raise self.error
        self.calls.append(("update", copy.deepcopy(kw)))

    def Select(self, **kw):
        self.calls.append(("select", kw))
        table = kw["table"]
        if not isinstance(table, str):
            table = table[0]
        return Rows(copy.deepcopy(self.rows.get(table, [])))

    def Execute(self, sql):
        self.calls.append(("execute", sql))

    def rollback(self):
        self.calls.append(("rollback",))

    def close(self):
        self.closed += 1


class Item(model.Record):
    _TABLE = "framework_item"
    SEARCHABLE_COLUMNS = ["name"]


class Target(model.Record):
    _TABLE = "framework_target"


class Joined(model.Record):
    _TABLE = "framework_joined"
    SEARCHABLE_COLUMNS = ["owner.name"]
    _FOREIGN_RELATIONS = {"owner": {"class": Target, "LookupKey": "ID"}}


class Compound(model.Record):
    _PRIMARY_KEY = ("left", "right")


class Version(model.VersionedRecord):
    _TABLE = "framework_version"


class LocalHooks(Item):
    def _PreCreate(self, cursor):
        self["name"] = self["name"].upper()

    def _PreSave(self, cursor):
        self["name"] = self["name"].upper()


class Veto(Item):
    def _PreCreate(self, cursor):
        return False

    def _PreSave(self, cursor):
        return False

    def _PostCreate(self, cursor):
        raise AssertionError("post-create ran after veto")

    def _PostSave(self, cursor):
        raise AssertionError("post-save ran after veto")


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.db = Connection()

    def test_none_hooks_and_create_snapshot(self):
        item = LocalHooks.Create(self.db, {"name": "abc"})
        self.assertEqual(item["name"], "ABC")
        self.assertEqual(item._Changes(), {})
        item["name"] = "xyz"
        self.assertIs(item.Save(), item)
        self.assertEqual(item["name"], "XYZ")
        self.assertEqual(item._Changes(), {})
        self.assertEqual([x[0] for x in self.db.calls].count("update"), 1)
        item.Save()
        self.assertEqual([x[0] for x in self.db.calls].count("update"), 1)

    def test_veto(self):
        self.assertIs(Veto.Create(self.db, {"name": "abc"}), False)
        item = Veto(self.db, {"ID": 3, "name": "abc"})
        item["name"] = "def"
        self.assertIs(item.Save(), False)
        self.assertEqual(self.db.calls, [])

    def test_missing_null_and_mutable_fields(self):
        item = Item(self.db, {"ID": 1, "data": {"x": 1}})
        item["data"]["x"] = 2
        item["nullable"] = None
        self.assertEqual(item._Changes(), {"data": {"x": 2}, "nullable": None})
        item.Save()
        item["data"]["x"] = 3
        self.assertEqual(item._Changes(), {"data": {"x": 3}})

    def test_equal_keys_different_fields(self):
        a = Item(self.db, {"ID": 1, "x": 2})
        b = Item(self.db, {"ID": 1, "y": 2})
        self.assertNotEqual(a, b)
        empty = Item(self.db, {})
        self.assertEqual(empty, empty)

    def test_loaded_vs_unloaded(self):
        target = Target(self.db, {"ID": 7, "name": "target"})
        a = Joined(self.db, {"ID": 1, "owner": target})
        b = Joined(self.db, {"ID": 1, "owner": 7})
        self.assertEqual(a, b)
        self.assertEqual(self.db.calls, [])
        self.assertEqual(a._Changes(), {})

    def test_cyclic_equality(self):
        a = Item(self.db, {"ID": 1})
        b = Item(self.db, {"ID": 1})
        a["self"] = a
        b["self"] = b
        self.assertEqual(a, b)

    def test_primary_key_types(self):
        item = Compound(self.db, {"left": 1, "right": 2})
        self.assertEqual(item.key, (1, 2))
        with self.assertRaises(ValueError):
            item.key = 1
        item.key = (3, 4)
        self.assertEqual(item.key, (3, 4))

    def test_version_key_and_snapshot(self):
        v = Version(self.db, {"ID": 1, "framework_versionID": 9, "name": "a"})
        self.assertEqual(model.BaseRecord._ValueOrPrimary(v), 9)
        v["name"] = "b"
        v.Save()
        self.assertEqual(v.key, 101)
        self.assertEqual(v._record["ID"], 101)
        self.assertEqual(v._Changes(), {})
        v.Save()
        self.assertEqual([name for name, value in self.db.calls].count("insert"), 1)

    def test_operational_error(self):
        self.db.error = OperationalError(1054, "unknown column")
        with self.assertRaises(model.BadFieldError):
            Item.Create(self.db, {"name": "abc"})
        obj = Item(self.db, {"ID": 1, "name": "abc"})
        obj["name"] = "changed"
        self.db.error = OperationalError(1205, "timeout")
        with self.assertRaises(model.DatabaseError):
            obj.Save()

    def test_incomplete_json_no_load(self):
        obj = Joined(self.db, {"ID": 1, "owner": 7})
        self.assertEqual(obj.__json__(complete=False), {"ID": 1, "owner": 7})
        self.assertEqual(self.db.calls, [])

    def test_search_does_not_mutate_conditions_or_tables(self):
        conditions = ["active = 1"]
        tables = ["framework_item"]
        list(Item.List(self.db, search="a'b", conditions=conditions, tables=tables))
        self.assertEqual(conditions, ["active = 1"])
        self.assertEqual(tables, ["framework_item"])
        self.assertIn(("escape", "%a'b%"), self.db.calls)
        self.assertIn("like '%a''b%'", self.db.calls[-1][1]["conditions"][-1])

    def test_related_search_joins_actual_field(self):
        tables = ("framework_joined",)
        list(
            Joined.List(
                self.db, search="alice", conditions=("active=1",), tables=tables
            )
        )
        kw = self.db.calls[-1][1]
        self.assertEqual(kw["table"], ["framework_joined", "framework_target"])
        self.assertEqual(kw["conditions"][0], "active=1")
        self.assertIn(
            "`framework_joined`.`owner` = `framework_target`.`ID`", kw["conditions"]
        )
        self.assertEqual(tables, ("framework_joined",))

    def test_versions_scope(self):
        list(Version.Versions(self.db, 9, "x=1 OR y=2"))
        self.assertTrue(self.db.calls[-1][1]["conditions"].endswith("AND (x=1 OR y=2)"))

    def test_mysql_disconnect_idempotent_and_native_rollback(self):
        db = self.db
        sqltalk.mysql = types.SimpleNamespace(Connect=lambda **kw: db)
        with patch.dict(
            sys.modules,
            {"uweb3": pkg, "uweb3.libs": libs, "uweb3.libs.sqltalk": sqltalk},
        ):
            connector = Mysql(None, {"mysql": {"database": "example"}}, None)
        connector.Rollback()
        self.assertIn(("rollback",), db.calls)
        connector.Disconnect()
        connector.Disconnect()
        self.assertEqual(db.closed, 1)


PROJECT_PATH = os.environ.get("UWEB3_PROJECT_MODEL")


@unittest.skipUnless(
    PROJECT_PATH, "Set UWEB3_PROJECT_MODEL to the unchanged project model"
)
class ProjectCompatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # passlib is not installed in this standalone harness. Import-only stub;
        # password hashing/authentication is not exercised by these tests.
        passlib = types.ModuleType("passlib")
        hashing = types.ModuleType("passlib.hash")
        hashing.pbkdf2_sha256 = object()
        spec = importlib.util.spec_from_file_location("warehouse_compat", PROJECT_PATH)
        cls.project = importlib.util.module_from_spec(spec)
        with patch.dict(
            sys.modules,
            {
                "uweb3": pkg,
                "uweb3.model": model,
                "passlib": passlib,
                "passlib.hash": hashing,
                spec.name: cls.project,
            },
        ):
            # The supplied legacy project model has invalid-escape warnings.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                spec.loader.exec_module(cls.project)
        # Match the framework's existing startup discovery contract.
        model.BaseRecord._SUBTYPES = dict(model.RecordTableNames())

    def setUp(self):
        self.db = Connection()

    def test_product_create_and_save(self):
        product = self.project.Product.Create(
            self.db, {"name": "Blue Label", "gs1": "", "sku": ""}
        )
        self.assertEqual(product["name"], "Blue_Label")
        self.assertIsNone(product["gs1"])
        self.assertEqual(product._Changes(), {})
        product["name"] = "Red Label"
        product.Save()
        self.assertEqual(product["name"], "Red_Label")
        self.assertEqual(product._Changes(), {})

    def test_supplier_and_api_user_hooks(self):
        supplier = self.project.Supplier.Create(
            self.db, {"name": "My Supplier", "gscode": "123456789012"}
        )
        self.assertEqual(supplier["gscode"], "1234567890")
        self.assertEqual(supplier["name"], "My_Supplier")
        api = self.project.Apiuser.Create(self.db, {"name": "Integration"})
        self.assertEqual(len(api["key"]), 32)
        self.assertEqual(api["active"], "true")

    def test_product_list_search_and_stock_relationship(self):
        list(self.project.Product.List(self.db, conditions=["name IS NOT NULL"]))
        self.assertIn(self.project.NOTDELETED, self.db.calls[-1][1]["conditions"])
        list(self.project.Product.Search(self.db, query="blue label"))
        self.assertIn(("escape", "blue_label"), self.db.calls)
        product = self.project.Product(self.db, {"ID": 1, "name": "P"})
        self.db.rows["stock"] = [{"ID": 8, "product": 1, "amount": 4}]
        children = list(product.Stock())
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["product"].key, 1)
        self.assertEqual(children[0]._Changes(), {})


if __name__ == "__main__":
    unittest.main()
