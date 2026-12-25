"""Contract tests with fake optional drivers and the actual framework code."""

import copy
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

import test_connection_lifecycle as lifecycle

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {
            "uweb3": lifecycle.package,
            "uweb3.connectors": lifecycle.connectors,
            name: module,
        },
    ):
        spec.loader.exec_module(module)
    return module


Mongo = load("uweb3.connectors.Mongo", "connectors/Mongo.py").Mongo
SqlAlchemy = load("uweb3.connectors.SqlAlchemy", "connectors/SqlAlchemy.py").SqlAlchemy
Memory = load("uweb3.connectors.Memory", "connectors/Memory.py").Memory
model = load("uweb3.model", "model.py")


class ObjectId:
    seq = 0

    def __init__(self, value=None):
        if value is None:
            type(self).seq += 1
            value = "%024x" % type(self).seq
        self.value = value.hex() if isinstance(value, bytes) else value.lower()

    @classmethod
    def is_valid(cls, value):
        if isinstance(value, bytes):
            return len(value) == 12
        if isinstance(value, str) and len(value) == 24:
            try:
                int(value, 16)
                return True
            except ValueError:
                pass
        return False

    def __str__(self):
        return self.value

    def __eq__(self, other):
        return type(other) is type(self) and self.value == other.value


class FakeCursor:
    def __init__(self, records):
        self.records = iter(records)
        self.closed = False

    def __iter__(self):
        return self.records

    def close(self):
        self.closed = True


class FakeCollection:
    def __init__(self):
        self.records = []
        self.write_concern = types.SimpleNamespace(acknowledged=True)
        self.writes = []
        self.last_filter = None
        self.last_cursor = None

    def _match(self, row, query):
        return all(
            key in row
            and row[key]
            == (value["$eq"] if isinstance(value, dict) and "$eq" in value else value)
            for key, value in query.items()
        )

    def insert_one(self, data):
        self.writes.append(("insert", copy.deepcopy(data)))
        data = copy.deepcopy(data)
        data.setdefault("_id", ObjectId())
        if any(row["_id"] == data["_id"] for row in self.records):
            raise ValueError("duplicate key")
        self.records.append(data)
        return types.SimpleNamespace(inserted_id=data["_id"])

    def find_one(self, query):
        self.last_filter = query
        return next(
            (copy.deepcopy(row) for row in self.records if self._match(row, query)),
            None,
        )

    def find(self, query):
        self.last_filter = query
        self.last_cursor = FakeCursor(
            [copy.deepcopy(row) for row in self.records if self._match(row, query)]
        )
        return self.last_cursor

    def replace_one(self, query, values, upsert):
        self.writes.append(
            ("replace", copy.deepcopy(query), copy.deepcopy(values), upsert)
        )
        for index, row in enumerate(self.records):
            if self._match(row, query):
                self.records[index] = copy.deepcopy(values)
                self.records[index].setdefault("_id", row["_id"])
                return types.SimpleNamespace(matched_count=1)
        return types.SimpleNamespace(matched_count=0)

    def delete_one(self, query):
        self.last_filter = query
        self.writes.append(("delete", query))
        for index, row in enumerate(self.records):
            if self._match(row, query):
                del self.records[index]
                return types.SimpleNamespace(deleted_count=1)
        return types.SimpleNamespace(deleted_count=0)


class FakeDatabase:
    def __init__(self):
        self.collections = {}

    def get_collection(self, name):
        return self.collections.setdefault(name, FakeCollection())


class FakeClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.database = FakeDatabase()
        self.close = Mock()

    def __getitem__(self, key):
        if key == "invalid":
            raise ValueError("invalid database")
        return self.database


class FakeEngine:
    def __init__(self, url, **kwargs):
        self.url = url
        self.kwargs = kwargs
        self.dispose = Mock()


class FakeSession:
    def __init__(self):
        self.close = Mock()
        self.rollback = Mock()


class Item(model.MongoRecord):
    _TABLE = "command"  # collides with real Database.command


class Custom(model.MongoRecord):
    _TABLE = "custom"
    _PRIMARY_KEY = "code"


class Transform(Item):
    def _PreCreate(self, cursor):
        self["name"] = self["name"].upper()

    def _PreSave(self, cursor):
        self["name"] = self["name"].upper()


class Veto(Item):
    def _PreCreate(self, cursor):
        return False

    def _PreSave(self, cursor):
        return False

    def _PreDelete(self):
        return False


class NoneDelete(Item):
    def _PreDelete(self):
        pass


class RequestScoped:
    _CONNECTOR = "memory"

    @classmethod
    def read(cls, manager):
        return manager.RelevantConnection(1)


class AlchemyModel(RequestScoped):
    _CONNECTOR = "sqlAlchemy"


class Tests(unittest.TestCase):
    def setUp(self):
        self.clients = []
        self.engines = []
        self.sessions = []
        self.bindings = []

        def mongo_client(**kwargs):
            client = FakeClient(**kwargs)
            self.clients.append(client)
            return client

        def engine(url, **kwargs):
            result = FakeEngine(url, **kwargs)
            self.engines.append(result)
            return result

        def sessionmaker(**kwargs):
            self.bindings.append(kwargs)

            def factory():
                result = FakeSession()
                self.sessions.append(result)
                return result

            return factory

        class URL:
            @classmethod
            def create(cls, **kwargs):
                return types.SimpleNamespace(**kwargs)

        pymongo = types.ModuleType("pymongo")
        pymongo.MongoClient = mongo_client
        bson = types.ModuleType("bson")
        bson.objectid = types.ModuleType("bson.objectid")
        bson.objectid.ObjectId = ObjectId
        sqlalchemy = types.ModuleType("sqlalchemy")
        sqlalchemy.create_engine = engine
        sqlalchemy.orm = types.ModuleType("sqlalchemy.orm")
        sqlalchemy.orm.sessionmaker = sessionmaker
        sqlalchemy.engine = types.ModuleType("sqlalchemy.engine")
        sqlalchemy.engine.url = types.ModuleType("sqlalchemy.engine.url")
        sqlalchemy.engine.url.URL = URL
        modules = {
            "pymongo": pymongo,
            "bson": bson,
            "bson.objectid": bson.objectid,
            "sqlalchemy": sqlalchemy,
            "sqlalchemy.orm": sqlalchemy.orm,
            "sqlalchemy.engine": sqlalchemy.engine,
            "sqlalchemy.engine.url": sqlalchemy.engine.url,
        }
        p = patch.dict(sys.modules, modules)
        p.start()
        self.addCleanup(p.stop)

    def manager(self, options):
        manager = lifecycle.ConnectionManager(None, options, False)
        for connector in (Mongo, SqlAlchemy, Memory):
            manager.RegisterConnector(connector)
        self.addCleanup(manager.DisconnectAll)
        manager.BeginRequest(object())
        return manager

    def test_mongo_client_db_lifetime_and_options(self):
        opts = {
            "mongo": {
                "database": "db",
                "port": "27018",
                "user": "u",
                "password": "p",
                "authsource": "admin",
            }
        }
        c = Mongo(None, opts, object())
        client = self.clients[0]
        self.assertIs(c.connection, client.database)
        self.assertEqual(client.kwargs["port"], 27018)
        self.assertEqual(client.kwargs["username"], "u")
        self.assertEqual(client.kwargs["authSource"], "admin")
        opts["mongo"]["database"] = "another"
        self.assertEqual(c.options["database"], "db")
        c.Disconnect()
        c.Disconnect()
        client.close.assert_called_once()
        self.assertFalse(hasattr(c, "connection"))

    def test_mongo_client_without_database_and_failed_initialization(self):
        c = Mongo(None, {}, object())
        self.assertIs(c.connection, self.clients[0])
        c.Disconnect()
        with self.assertRaises(ConnectionError) as ctx:
            Mongo(None, {"mongo": {"database": "invalid"}}, object())
        self.assertIsInstance(ctx.exception.__cause__, ValueError)
        self.clients[-1].close.assert_called_once()

    def test_mongo_manager_and_model_crud(self):
        manager = self.manager({"mongo": {"database": "db"}})
        item = Item.Create(manager, {"name": "one", "remove": True, "nested": [1]})
        key = item.key
        self.assertEqual(Item.FromPrimary(manager, str(key))["name"], "one")
        item["nested"].append(2)
        del item["remove"]
        item.Save()
        self.assertEqual(Item.FromPrimary(manager, key)["nested"], [1, 2])
        self.assertNotIn("remove", Item.FromPrimary(manager, key))
        self.assertEqual(item._Changes(), {})
        manager.PostRequest()
        manager.BeginRequest(object())
        self.assertEqual(len(list(Item.List(manager))), 1)
        self.assertEqual(len(self.clients), 1)
        Item.DeletePrimary(manager, str(key))
        with self.assertRaises(model.NotExistError):
            Item.FromPrimary(manager, key)

    def test_mongo_hooks_noop_veto_and_snapshot(self):
        db = FakeDatabase()
        self.assertIs(Veto.Create(db, {"name": "a"}), False)
        item = Transform.Create(db, {"name": "a"})
        self.assertEqual(item["name"], "A")
        self.assertEqual(item._Changes(), {})
        item["name"] = "b"
        item.Save()
        self.assertEqual(Transform.FromPrimary(db, item.key)["name"], "B")
        self.assertEqual(item._Changes(), {})
        collection = Transform.Collection(db)
        before = len(collection.writes)
        item.Save()
        self.assertEqual(len(collection.writes), before)
        veto = Veto(db, dict(item))
        veto["name"] = "c"
        self.assertIs(veto.Save(), False)
        self.assertIs(veto.Delete(), False)
        self.assertEqual(len(collection.writes), before)

    def test_mongo_create_never_overwrites_save_never_resurrects(self):
        db = FakeDatabase()
        item = Item.Create(db, {"name": "one"})
        with self.assertRaises(ValueError):
            Item.Create(db, {"_id": item.key, "name": "duplicate"})
        self.assertEqual(Item.FromPrimary(db, item.key)["name"], "one")
        original = copy.deepcopy(item._record)
        Item.DeletePrimary(db, item.key)
        item["name"] = "edited"
        with self.assertRaises(model.NotExistError):
            item.Save()
        self.assertEqual(item._record, original)

    def test_mongo_immutable_id_and_custom_key(self):
        db = FakeDatabase()
        item = Item.Create(db, {"name": "one"})
        item.key = ObjectId()
        with self.assertRaises(ValueError):
            item.Save()
        custom = Custom.Create(db, {"code": "alpha", "name": "a"})
        self.assertEqual(custom.key, "alpha")
        physical = custom["_id"]
        custom["code"] = "beta"
        custom.Save()
        self.assertEqual(Custom.FromPrimary(db, "beta")["_id"], physical)
        with self.assertRaises(ValueError):
            Custom.Create(db, {"name": "no key"})

    def test_exact_string_id_before_objectid_fallback(self):
        db = FakeDatabase()
        oid = ObjectId()
        text_id = str(oid)
        Item.Create(db, {"_id": oid, "name": "native object"})
        item = Item.Create(db, {"_id": text_id, "name": "literal text"})
        self.assertEqual(item.key, text_id)
        self.assertEqual(Item.FromPrimary(db, text_id)["name"], "literal text")
        Item.DeletePrimary(db, text_id)
        self.assertEqual(Item.FromPrimary(db, text_id)["name"], "native object")
        Item.DeletePrimary(db, text_id)
        with self.assertRaises(model.NotExistError):
            Item.FromPrimary(db, oid)

    def test_mongo_filter_mapping_is_not_raw_operator(self):
        db = FakeDatabase()
        Item.Create(db, {"name": "one"})
        with self.assertRaises(model.NotExistError):
            Item.FromPrimary(db, {"$ne": None})
        coll = Item.Collection(db)
        self.assertEqual(coll.last_filter, {"_id": {"$eq": {"$ne": None}}})
        Item.DeletePrimary(db, {"$ne": None})
        self.assertEqual(len(coll.records), 1)
        with self.assertRaises(ValueError):
            Item.DeletePrimary(db, None)

    def test_mongo_cursor_closed_and_none_delete_hook(self):
        db = FakeDatabase()
        item = NoneDelete.Create(db, {"name": "one"})
        generator = NoneDelete.List(db)
        next(generator)
        generator.close()
        self.assertTrue(NoneDelete.Collection(db).last_cursor.closed)
        item.Delete()
        self.assertFalse(item)
        self.assertFalse(NoneDelete.Collection(db).records)

    def test_mongo_unacknowledged_write_rejected(self):
        db = FakeDatabase()
        coll = Item.Collection(db)
        coll.write_concern.acknowledged = False
        with self.assertRaises(model.DatabaseError):
            Item.Create(db, {"name": "x"})
        self.assertEqual(coll.writes, [])

    def test_sqlalchemy_session_engine_lifecycle(self):
        opts = {
            "sqlAlchemy": {
                "host": "db",
                "port": "3307",
                "user": "u",
                "password": "a@:/#b",
                "database": "app",
                "driver": "mysql+pymysql",
                "charset": "utf8mb4",
            }
        }
        manager = self.manager(opts)
        first = AlchemyModel.read(manager)
        self.assertIs(first, AlchemyModel.read(manager))
        engine = self.engines[0]
        self.assertEqual(engine.url.password, "a@:/#b")
        self.assertEqual(engine.url.port, 3307)
        self.assertEqual(engine.url.query, {"charset": "utf8mb4"})
        self.assertIs(self.bindings[0]["bind"], engine)
        self.assertFalse(self.bindings[0]["expire_on_commit"])
        manager.RollbackAll()
        first.rollback.assert_called_once()
        manager.PostRequest()
        first.close.assert_called_once()
        engine.dispose.assert_not_called()
        manager.BeginRequest(object())
        second = AlchemyModel.read(manager)
        self.assertIsNot(first, second)
        self.assertEqual(len(self.engines), 1)
        manager.DisconnectAll()
        second.close.assert_called_once()
        engine.dispose.assert_called_once()

    def test_sqlalchemy_abandoned_request_cleanup(self):
        manager = self.manager({})
        old_request = manager.request
        first = AlchemyModel.read(manager)
        manager.BeginRequest(object())
        first.close.assert_called_once()
        second = AlchemyModel.read(manager)
        self.assertIsNot(first, second)
        manager.PostRequest(old_request)
        second.close.assert_not_called()
        self.assertIs(AlchemyModel.read(manager), second)

    def test_sqlalchemy_reset_failure_evicts_pool(self):
        manager = self.manager({})
        session = AlchemyModel.read(manager)
        session.close.side_effect = RuntimeError("close failed")
        with self.assertLogs("uweb3.connections", level="ERROR"):
            manager.PostRequest()
        self.engines[0].dispose.assert_called_once()
        manager.BeginRequest(object())
        self.assertIsNot(AlchemyModel.read(manager), session)
        self.assertEqual(len(self.engines), 2)

    def test_sqlalchemy_initialization_failure_disposes_engine(self):
        import sqlalchemy.orm

        error = RuntimeError("session factory failed")
        with patch.object(sqlalchemy.orm, "sessionmaker", side_effect=error):
            with self.assertRaises(ConnectionError) as ctx:
                SqlAlchemy(None, {}, object())
        self.assertIs(ctx.exception.__cause__, error)
        self.engines[0].dispose.assert_called_once()

    def test_sqlalchemy_legacy_url_constructor(self):
        import sqlalchemy.engine.url

        class OldURL:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        with patch.object(sqlalchemy.engine.url, "URL", OldURL):
            c = SqlAlchemy(None, {"sqlAlchemy": {"password": "p@:/x"}}, object())
        self.addCleanup(c.Disconnect)
        self.assertEqual(c.engine().url.password, "p@:/x")

    def test_sqlalchemy_disconnect_idempotent(self):
        c = SqlAlchemy(None, {}, object())
        sess, engine = c.connection, c.engine()
        c.Disconnect()
        c.Disconnect()
        sess.close.assert_called_once()
        engine.dispose.assert_called_once()
        self.assertFalse(hasattr(c, "connection"))
        with self.assertRaises(RuntimeError):
            c.engine()

    def test_memory_isolation_and_reference_cleanup(self):
        request = object()
        first, second = Memory(None, {}, request), Memory(None, {}, object())
        reference = first.DATA
        first.DATA["key"] = 1
        self.assertEqual(second.DATA, {})
        self.assertEqual(first.connection, (request,))
        first.Disconnect()
        first.Disconnect()
        self.assertEqual(reference, {})
        self.assertFalse(hasattr(first, "connection"))
        manager = self.manager({})
        one = RequestScoped.read(manager)
        manager.BeginRequest(object())
        self.assertIsNot(one[0], RequestScoped.read(manager)[0])

    def test_mongo_finalizer_never_closes_client(self):
        manager = self.manager({"mongo": {"database": "db"}})
        Item.Create(manager, {"name": "one"})
        manager.__del__()
        self.clients[0].close.assert_not_called()
        manager.DisconnectAll()
        self.clients[0].close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
