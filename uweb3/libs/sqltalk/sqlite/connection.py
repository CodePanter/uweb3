#!/usr/bin/python3
"""This module implements the Connection class, which sets up a connection to
an SQLite database. From this connection, cursor objects can be created, which
use the escaping and character encoding facilities offered by the connection.
"""

__author__ = ("Elmer de Looff <elmer@underdark.nl>", "Jan Klopper <jan@underdark.nl>")
__version__ = "0.3"

# Standard modules
import sqlite3
import datetime
import logging
import math
import os
import queue
import threading

# Application specific modules
from . import cursor, converters
from .. import escaping, sqlresult

COMMIT = object()
ROLLBACK = object()
CLOSE = object()
NAMED_TYPE_SELECT = "SELECT `name` FROM `sqlite_master` where `type`=?"


def EscapeLiteral(obj):
    """Quote one SQLite value for a legacy SQL expression, not a bound parameter."""
    escaping.ValidateLiteral(obj)
    if obj is None:
        return "NULL"
    if isinstance(obj, bool):
        return str(int(obj))
    if isinstance(obj, int):
        # Convert through int, not a subclass's potentially overridden __str__.
        return str(int(obj))
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("Non-finite SQL literal")
        return repr(float(obj))
    if isinstance(obj, str):
        obj = str(obj)
        if "\x00" in obj:
            # SQLite query text itself cannot contain NUL; preserve the value.
            return "CAST(X'%s' AS TEXT)" % obj.encode("utf-8").hex()
        return "'" + obj.replace("'", "''") + "'"
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return "X'%s'" % bytes(obj).hex()
    try:
        adapted = sqlite3.adapt(obj)
    except sqlite3.ProgrammingError:
        raise TypeError("Unsupported SQLite value: %s" % type(obj).__name__) from None
    if type(adapted) is type(obj):
        raise TypeError("SQLite adapter did not produce a SQL value")
    return EscapeLiteral(adapted)


def EscapeValues(obj):
    """Retain the module-level legacy escaping interface."""
    return escaping.EscapeValues(obj, EscapeLiteral)


def EscapeSequence(values):
    return escaping.EscapeSequence(values, EscapeLiteral)


def EscapeLikePattern(value, prefix=False, suffix=False):
    return escaping.EscapeLikePattern(value, EscapeLiteral, prefix, suffix)


class SQLiteEscaping:
    """Keep SQLite's connection and threaded connection static API."""

    EscapeIdentifier = staticmethod(escaping.EscapeIdentifier)
    EscapeField = staticmethod(escaping.EscapeField)
    EscapeLiteral = staticmethod(EscapeLiteral)
    EscapeSequence = staticmethod(EscapeSequence)
    EscapeValues = staticmethod(EscapeValues)
    EscapeLikePattern = staticmethod(EscapeLikePattern)


def _AgeSeconds(value):
    if value is None:
        return None
    timestamp = converters.ConvertTimestamp(value)
    return (datetime.datetime.now(datetime.timezone.utc) - timestamp).total_seconds()


class Connection(SQLiteEscaping, sqlite3.Connection):
    def __init__(self, *args, **kwds):
        db_name = os.path.splitext(
            os.path.split(os.fsdecode(args[0] if args else kwds["database"]))[1]
        )[0]
        self.logger = logging.getLogger("sqlite_%s" % db_name)
        self.counter_transactions = 0
        self.counter_queries = 0
        self.charset = "utf-8"
        self.queries = []
        if kwds.pop("debug", False):
            self.logger.setLevel(logging.DEBUG)
        else:
            self.logger.setLevel(logging.WARNING)
        self.autocommit_mode = kwds.pop("autocommit", True)
        self.logger.disabled = bool(kwds.pop("disable_log", False))
        sqlite3.Connection.__init__(self, *args, **kwds)
        self.create_function("sqltalk_age_seconds", 1, _AgeSeconds)

    def __enter__(self):
        """Starts a transaction."""
        self.logger.debug("Beginning new transaction.")
        return cursor.Cursor(self)

    def __exit__(self, exc_type, _exc_value, _exc_traceback):
        """End of transaction: commits , or rolls back on failure."""
        if exc_type:
            self.rollback()
            self.logger.warning("Transaction was rolled back.")
        elif self.autocommit_mode:
            try:
                self.commit()
            except BaseException:
                try:
                    self.rollback()
                except Exception:
                    self.logger.exception("Rollback after failed commit also failed.")
                raise
            self.logger.debug("Transaction committed.")

    def autocommit(self, value):
        self.autocommit_mode = value

    def commit(self):
        sqlite3.Connection.commit(self)

    def rollback(self):
        sqlite3.Connection.rollback(self)

    def ShowTables(self):
        result = self.execute(NAMED_TYPE_SELECT, ("table",)).fetchall()
        return [row[0] for row in result]

    def Query(self, query_string, cur):
        self.counter_queries += 1

        if not cur:
            cur = cursor.Cursor(self)

        result = cur.cursor.execute(query_string)
        stored_result = cur.cursor.fetchall()
        if stored_result:
            fields = list(stored_result[0])
        else:
            fields = []
        return sqlresult.ResultSet(
            affected=result.rowcount,
            charset="utf-8",
            fields=fields,
            insertid=result.lastrowid,
            query=query_string,
            result=stored_result,
        )


class ThreadedConnection(SQLiteEscaping, threading.Thread):
    """Serialize database access on the connection's owning thread."""

    def __init__(self, *args, **kwds):
        super().__init__(daemon=True)
        db_name = os.path.splitext(
            os.path.split(os.fsdecode(args[0] if args else kwds["database"]))[1]
        )[0]
        self.logger = logging.getLogger("sqlite_%s" % db_name)
        self.autocommit_mode = kwds.pop("autocommit", True)
        self.sqlite_args = args
        self.sqlite_kwds = kwds
        self.queries = queue.Queue(1)
        self.transaction_lock = threading.RLock()
        self._startup = queue.Queue(1)
        self._closed = False
        self.start()
        self._ProcessResponse(self._startup)

    def __enter__(self):
        self.transaction_lock.acquire()
        try:
            if self._closed:
                raise sqlite3.ProgrammingError("Connection is closed")
            return cursor.Cursor(self)
        except BaseException:
            self.transaction_lock.release()
            raise

    def __exit__(self, exc_type, _exc_value, _exc_traceback):
        try:
            if exc_type:
                self.rollback()
                self.logger.warning("Transaction was rolled back.")
            elif self.autocommit_mode:
                try:
                    self.commit()
                except BaseException:
                    try:
                        self.rollback()
                    except Exception:
                        self.logger.exception(
                            "Rollback after failed commit also failed."
                        )
                    raise
        finally:
            self.transaction_lock.release()

    def autocommit(self, value):
        with self.transaction_lock:
            self.autocommit_mode = value

    def commit(self):
        return self.execute(COMMIT)

    def _Submit(self, query, args=(), many=False):
        with self.transaction_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Connection is closed")
            response = queue.Queue(1)
            self.queries.put((query, args, response, many))
            return self._ProcessResponse(response)

    def execute(self, query, args=()):
        return self._Submit(query, args)

    def executemany(self, query, args=()):
        return self._Submit(query, args, True)

    def rollback(self):
        return self.execute(ROLLBACK)

    def close(self):
        with self.transaction_lock:
            if self._closed:
                return
            try:
                self._Submit(CLOSE)
            finally:
                self._closed = True
                self.join()

    def run(self):
        try:
            connection = Connection(*self.sqlite_args, **self.sqlite_kwds)
        except BaseException as error:
            self._startup.put(error)
            return
        self._startup.put(None)
        while True:
            query, args, response, many = self.queries.get()
            try:
                if query is COMMIT:
                    response.put(connection.commit())
                elif query is ROLLBACK:
                    response.put(connection.rollback())
                elif query is CLOSE:
                    response.put(connection.close())
                else:
                    execute = connection.executemany if many else connection.execute
                    result = execute(query, args)
                    response.put(
                        SqliteResult(
                            result.fetchall(),
                            result.description,
                            result.rowcount,
                            result.lastrowid,
                        )
                    )
            except BaseException as error:
                response.put(error)
            if query is CLOSE:
                return

    @staticmethod
    def _ProcessResponse(response):
        response = response.get()
        if isinstance(response, BaseException):
            raise response
        return response

    def ShowTables(self):
        result = self.execute(NAMED_TYPE_SELECT, ("table",)).fetchall()
        return [row[0] for row in result]


class SqliteResult:
    def __init__(self, result, description, rowcount, lastrowid):
        self.result = result
        self.description = description
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchall(self):
        return self.result


# FIXME(Elmer): This needs defining in one place, not in each and every file.
DataError = sqlite3.DataError
DatabaseError = sqlite3.DatabaseError
Error = sqlite3.Error
IntegrityError = sqlite3.IntegrityError
InterfaceError = sqlite3.InterfaceError
InternalError = sqlite3.InternalError
NotSupportedError = sqlite3.NotSupportedError
OperationalError = sqlite3.OperationalError
