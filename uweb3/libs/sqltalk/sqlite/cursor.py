#!/usr/bin/python3
"""SQLTalk SQLite Cursor class."""

__author__ = ("Elmer de Looff <elmer@underdark.nl>", "Jan Klopper <jan@underdark.nl>")
__version__ = "0.5"

import sqlite3

from .. import sqlresult
from ..cursor import QueryBuilder


class Cursor(QueryBuilder):
    def __init__(self, connection):
        self.connection = connection
        # ThreadedConnection executes on its owner thread.
        self.cursor = (
            connection.cursor() if hasattr(connection, "cursor") else connection
        )

    def Execute(self, query, args=(), many=False):
        """Execute SQL, optionally binding native SQLite parameters."""
        args = (
            tuple(tuple(row) if not isinstance(row, dict) else row for row in args)
            if many
            else (args if isinstance(args, dict) else tuple(args))
        )
        try:
            result = (
                self.cursor.executemany(query, args)
                if many
                else self.cursor.execute(query, args)
            )
            fieldnames = [field[0] for field in (result.description or ())]
            rows = result.fetchall() if result.description else []
        except Exception:
            self.connection.logger.exception("Exception during query execution")
            raise
        return sqlresult.ResultSet(
            affected=len(rows) if result.description else result.rowcount,
            charset="utf-8",
            fields=fieldnames,
            insertid=result.lastrowid,
            query=(query, args),
            result=rows,
        )

    _Execute = Execute

    def Insert(self, table, values, escape=True):
        if not values:
            raise ValueError("Must insert 1 or more value")
        single = isinstance(values, dict)
        rows = [values] if single else list(values)
        fields = list(rows[0])
        if not fields or any(set(row) != set(fields) for row in rows):
            raise ValueError("All insert rows must have the same nonempty fields")
        quote = self.connection.EscapeField if escape else self.NoEscapeField
        target = "{} ({})".format(
            quote(table),
            ", ".join(self.connection.EscapeIdentifier(key) for key in fields),
        )
        if not escape:
            literals = ", ".join(
                "(%s)" % ", ".join(str(row[key]) for key in fields) for row in rows
            )
            return self.Execute(f"INSERT INTO {target} VALUES {literals}")
        # Bind native values; bulk executemany has no single generated insert ID.
        placeholders = ", ".join("?" for key in fields)
        if single:
            return self.Execute(
                f"INSERT INTO {target} VALUES ({placeholders})",
                tuple(values[key] for key in fields),
            )
        # Keep executemany to avoid SQLite's per-statement parameter limit.
        return self.Execute(
            f"INSERT INTO {target} VALUES ({placeholders})",
            (tuple(row[key] for key in fields) for row in rows),
            many=True,
        )

    def Select(
        self,
        table,
        fields=None,
        conditions=None,
        order=None,
        group=None,
        limit=None,
        offset=0,
        escape=True,
        totalcount=False,
        distinct=False,
    ):
        quote = self.connection.EscapeField if escape else self.NoEscapeField
        query = self._SelectQuery(table, fields, conditions, group, escape, distinct)
        return self.ExecuteSelect(
            query,
            self._StringOrder(order, quote),
            self._StringLimit(limit, offset),
            totalcount,
        )

    def ExecuteSelect(self, query, order="", limit="", totalcount=False):
        if not (totalcount and limit):
            return self.Execute(f"{query} {order} {limit}")
        # A read-only savepoint keeps both SELECTs in the same SQLite snapshot,
        # including when the connection has not started an implicit transaction.
        self.Execute("SAVEPOINT sqltalk_count")
        try:
            result = self.Execute(f"{query} {order} {limit}")
            result.affected = self.Execute(
                "SELECT COUNT(*) FROM (%s) AS sqltalk_count" % query
            )[0][0]
        except BaseException:
            self.Execute("ROLLBACK TO sqltalk_count")
            raise
        finally:
            self.Execute("RELEASE sqltalk_count")
        return result

    def Update(
        self,
        table,
        values,
        conditions,
        order=None,
        limit=None,
        offset=None,
        escape=True,
    ):
        if not values:
            raise ValueError("Must update 1 or more value")
        quote = self.connection.EscapeField if escape else self.NoEscapeField
        if escape:
            assignments = ", ".join(
                "%s=?" % self.connection.EscapeIdentifier(key) for key in values
            )
            args = tuple(values.values())
        else:
            assignments = ", ".join(
                f"{self.connection.EscapeIdentifier(key)}={value}"
                for key, value in values.items()
            )
            args = ()
        table = self._StringTable(table, quote)
        condition = self._MutationCondition(
            table, conditions, order, limit, offset or 0, quote
        )
        return self.Execute(f"UPDATE {table} SET {assignments} WHERE {condition}", args)

    def Delete(self, table, conditions, order=None, limit=None, offset=0, escape=True):
        quote = self.connection.EscapeField if escape else self.NoEscapeField
        table = self._StringTable(table, quote)
        condition = self._MutationCondition(
            table, conditions, order, limit, offset, quote
        )
        return self.Execute(f"DELETE FROM {table} WHERE {condition}")

    def _MutationCondition(self, table, conditions, order, limit, offset, quote):
        condition = self._StringConditions(conditions, quote)
        if limit is None:
            return condition
        # ORDER/LIMIT on native UPDATE/DELETE depends on a SQLite build option.
        # Rowid subquery works across normal builds. WITHOUT ROWID tables may use
        # unrestricted mutations; limited mutations on those are not supported.
        # A user-defined "rowid" column can shadow the implicit rowid. Never
        # select rows through such an alias; this could modify too many records.
        columns = {
            name.lower()
            for name in self.Execute("SELECT * FROM %s LIMIT 0" % table).fieldnames
        }
        identity = next(
            (name for name in ("rowid", "_rowid_", "oid") if name not in columns), None
        )
        if identity is None:
            raise self.NotSupportedError("No unshadowed rowid for limited mutation")
        return "{} IN (SELECT {} FROM {} WHERE {} {} {})".format(
            identity,
            identity,
            table,
            condition,
            self._StringOrder(order, quote),
            self._StringLimit(limit, offset),
        )

    def AgeSeconds(self, field):
        return "sqltalk_age_seconds(%s)" % self.connection.EscapeField(field)

    def Describe(self, table, field=""):
        # SQLite's table_info result has its native metadata columns.
        result = self.Execute(
            "PRAGMA table_info(%s)" % self.connection.EscapeField(table)
        )
        if field:
            result.result = [row for row in result if row["name"] == field]
            result.affected = len(result)
        return result

    def SelectTables(self, contains=None, exact=False):
        tables = self.Execute("SELECT name FROM sqlite_master WHERE type='table'")
        if contains:
            return {
                row[0]
                for row in tables
                if (row[0] == contains if exact else contains in row[0])
            }
        return {row[0] for row in tables}

    def Truncate(self, table):
        # SQLite has no TRUNCATE; DELETE preserves AUTOINCREMENT sequence state.
        return self.Delete(table, "1")

    DatabaseError = sqlite3.DatabaseError
    DataError = sqlite3.DataError
    Error = sqlite3.Error
    IntegrityError = sqlite3.IntegrityError
    InterfaceError = sqlite3.InterfaceError
    InternalError = sqlite3.InternalError
    NotSupportedError = sqlite3.NotSupportedError
    OperationalError = sqlite3.OperationalError
    ProgrammingError = sqlite3.ProgrammingError
    Warning = sqlite3.Warning
