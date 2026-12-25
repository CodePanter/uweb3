"""Standalone regression tests for connector lifetime, with stub backends."""

import importlib.util
import pathlib
import sys
import types
import unittest
import weakref
import gc

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Isolate absent third-party database packages. Load the real base connector
# and real manager from the replacement files, not a copied implementation.
_absent = object()
_previous = {
    name: sys.modules.get(name, _absent)
    for name in ("uweb3", "uweb3.connectors", "uweb3.connections")
}
package = types.ModuleType("uweb3")
package.__path__ = [str(ROOT)]
connectors = types.ModuleType("uweb3.connectors")
connectors.__path__ = [str(ROOT / "connectors")]
sys.modules["uweb3"] = package
sys.modules["uweb3.connectors"] = connectors


class PageMaker:
    def __init__(self, request, manager):
        self.req = request
        self.manager = manager

    def read(self, model):
        return model(self.manager).read()


package.PageMaker = PageMaker

# The real connector package initializer imports all backends. Execute its
# base declaration first to define stubs derived from the actual Connector.
base_source = (ROOT / "connectors" / "__init__.py").read_text()
exec(
    base_source.split("from .SignedCookie import SignedCookie")[0], connectors.__dict__
)
Connector = connectors.Connector


class Persistent(Connector):
    def __init__(self, config, options, request, debug):
        self.connection = self
        self.closed = 0
        self.rollbacks = 0

    def Disconnect(self):
        self.closed += 1

    def Rollback(self):
        self.rollbacks += 1


class Mysql(Persistent):
    pass


class Mongo(Persistent):
    pass


class Sqlite(Persistent):
    pass


class SqlAlchemy(Persistent):
    pass


class Memory(Persistent):
    pass


class SignedCookie(Connector):
    PERSISTENT = False

    def __init__(self, config, options, request, debug):
        self.connection = request
        self.closed = 0

    def Disconnect(self):
        self.closed += 1
        del self.connection


class Broken(SignedCookie):
    def Disconnect(self):
        self.closed += 1
        raise RuntimeError("disconnect failed")


class Other(SignedCookie):
    pass


class NoPersistenceFlag:
    @classmethod
    def Name(cls):
        return "legacy"

    def __init__(self, config, options, request, debug):
        self.connection = self

    def Disconnect(self):
        pass


class BrokenConstructor(Connector):
    def __init__(self, *args):
        raise KeyError("missing configuration")


for handler in (Mysql, Mongo, Sqlite, SqlAlchemy, Memory, SignedCookie):
    setattr(connectors, handler.__name__, handler)

spec = importlib.util.spec_from_file_location(
    "uweb3.connections", ROOT / "connections.py"
)
manager_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = manager_module
spec.loader.exec_module(manager_module)
ConnectionManager = manager_module.ConnectionManager
# Do not leave fake packages installed during discovery of unrelated tests.
for _name, _module in _previous.items():
    if _module is _absent:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module


class Request:
    pass


class Model:
    _CONNECTOR = "signedCookie"

    def __init__(self, manager):
        self.manager = manager

    def read(self):
        return self.manager.RelevantConnection(1)


class Database(Model):
    _CONNECTOR = "mysql"


class BrokenModel(Model):
    _CONNECTOR = "broken"


class OtherModel(Model):
    _CONNECTOR = "other"


class LegacyModel(Model):
    _CONNECTOR = "legacy"


class BrokenConstructorModel(Model):
    _CONNECTOR = "brokenConstructor"


class MissingModel(Model):
    _CONNECTOR = "missing"


class LifetimeTests(unittest.TestCase):
    def setUp(self):
        self.manager = ConnectionManager(None, {}, False)
        self.addCleanup(self.manager.DisconnectAll)
        self.a, self.b = Request(), Request()
        self.manager.RegisterConnector(Broken)
        self.manager.RegisterConnector(Other)
        self.manager.RegisterConnector(NoPersistenceFlag)
        self.manager.RegisterConnector(BrokenConstructor)

    def test_default_persistence(self):
        self.assertTrue(Connector.PERSISTENT)
        self.assertFalse(SignedCookie.PERSISTENT)

    def test_persistent_connection_reused(self):
        self.manager.BeginRequest(self.a)
        connection = Database(self.manager).read()
        self.manager.PostRequest()
        self.assertEqual(connection.closed, 0)
        self.manager.BeginRequest(self.b)
        self.assertIs(Database(self.manager).read(), connection)

    def test_request_connection_released(self):
        self.manager.BeginRequest(self.a)
        self.assertIs(Model(self.manager).read(), self.a)
        self.manager.PostRequest(self.a)
        self.assertNotIn("signedCookie", self.manager._ConnectionManager__connections)
        self.manager.BeginRequest(self.b)
        self.assertIs(Model(self.manager).read(), self.b)

    def test_begin_request_recovers_skipped_cleanup(self):
        self.manager.BeginRequest(self.a)
        self.assertIs(Model(self.manager).read(), self.a)
        retained = Database(self.manager).read()
        self.manager.BeginRequest(self.b)
        self.assertIs(Model(self.manager).read(), self.b)
        self.assertIs(Database(self.manager).read(), retained)

    def test_repeated_begin_is_idempotent(self):
        self.manager.BeginRequest(self.a)
        Model(self.manager).read()
        original = self.manager._ConnectionManager__connections["signedCookie"]
        self.manager.BeginRequest(self.a)
        Model(self.manager).read()
        self.assertIs(
            self.manager._ConnectionManager__connections["signedCookie"], original
        )
        self.assertEqual(original.closed, 0)

    def test_late_cleanup_does_not_close_new_request(self):
        self.manager.BeginRequest(self.a)
        Model(self.manager).read()
        self.manager.BeginRequest(self.b)
        Model(self.manager).read()
        self.manager.PostRequest(self.a)
        self.assertIs(Model(self.manager).read(), self.b)
        self.assertIs(self.manager.request, self.b)

    def test_failed_disconnect_does_not_prevent_other_cleanup(self):
        self.manager.BeginRequest(self.a)
        BrokenModel(self.manager).read()
        OtherModel(self.manager).read()
        other = self.manager._ConnectionManager__connections["other"]
        with self.assertLogs("uweb3.connections", level="ERROR"):
            self.manager.PostRequest()
        self.assertEqual(other.closed, 1)
        self.assertNotIn("broken", self.manager._ConnectionManager__connections)
        self.assertNotIn("other", self.manager._ConnectionManager__connections)
        self.manager.BeginRequest(self.b)
        self.assertIs(BrokenModel(self.manager).read(), self.b)
        with self.assertLogs("uweb3.connections", level="ERROR"):
            self.manager.PostRequest()

    def test_no_request_after_cleanup(self):
        self.manager.BeginRequest(self.a)
        Model(self.manager).read()
        self.manager.PostRequest()
        with self.assertRaisesRegex(TypeError, "No active request"):
            Model(self.manager).read()
        self.manager.PostRequest()

    def test_releases_request_reference(self):
        request = Request()
        ref = weakref.ref(request)
        self.manager.BeginRequest(request)
        Model(self.manager).read()
        self.manager.PostRequest()
        del request
        gc.collect()
        self.assertIsNone(ref())

    def test_legacy_connector_default_persistent(self):
        self.manager.BeginRequest(self.a)
        connection = LegacyModel(self.manager).read()
        self.manager.PostRequest()
        self.manager.BeginRequest(self.b)
        self.assertIs(LegacyModel(self.manager).read(), connection)

    def test_legacy_stack_lookup_checks_owner(self):
        # The helper's direct RelevantConnection call is one frame shallower
        # than the normal context-manager/proxy call, so start at frame 2.
        self.manager.requestdepth = 2
        self.assertIs(PageMaker(self.a, self.manager).read(Model), self.a)
        self.assertIs(PageMaker(self.b, self.manager).read(Model), self.b)

    def test_missing_connector_vs_constructor_error(self):
        self.manager.BeginRequest(self.a)
        with self.assertRaisesRegex(TypeError, "No connector"):
            MissingModel(self.manager).read()
        with self.assertRaisesRegex(KeyError, "missing configuration"):
            BrokenConstructorModel(self.manager).read()
        self.assertNotIn(
            "brokenConstructor", self.manager._ConnectionManager__connections
        )

    def test_disconnect_all_closes_persistent_once(self):
        self.manager.BeginRequest(self.a)
        connection = Database(self.manager).read()
        Model(self.manager).read()
        self.manager.DisconnectAll()
        self.manager.DisconnectAll()
        self.assertEqual(connection.closed, 1)
        self.assertEqual(self.manager._ConnectionManager__connections, {})


if __name__ == "__main__":
    unittest.main()
