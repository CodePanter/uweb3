#!/usr/bin/python
"""SQLTalk MySQL Cursor class."""

__author__ = ("Elmer de Looff <elmer@underdark.nl>", "Jan Klopper <jan@underdark.nl>")
__version__ = "0.13"

# Standard modules
import warnings
import pymysql
from ..cursor import QueryBuilder


class ReturnObject(tuple):
    """An object that functions as a tuple but has more required attributes."""

    def __new__(cls, connection, results):
        """Creates the immutable tuple."""
        return super().__new__(cls, tuple(results))

    def __init__(self, connection, results):
        """Adds the required attributes."""
        if connection._result is not None:
            self.insertid = connection._result.insert_id
        else:
            self.insertid = None


class Cursor(QueryBuilder, pymysql.cursors.DictCursor):
    """Cursor to execute database interaction with, within a transaction."""

    def _Execute(self, query):
        """Actually executes the query and returns the result of it.

        Arguments:
          @ query: basestring,
            Fully formatted sql statement to execute. In case of unicode, the
            string is encoded to the local character set before it is passed on
            to the server.

        Returns:
          sqlresult.ResultSet instance holding all query result data.
        """
        # TODO(Elmer): Fix this so that arguments can be given independent of the
        # query they belong to. This enables proper SelectTables and enables a host
        # of other escaping things to start working properly.
        #   Refer to MySQLdb.cursor code (~line 151) to see how this works.
        self._LogQuery(query)
        return self.connection.Query(query.strip(), self)

    def _LogQuery(self, query):
        connection = self.connection
        if not isinstance(query, str):
            query = str(query, connection.encoding, errors="replace")
        connection.logger.debug(query)
        connection.queries.append(query)

    def Delete(self, table, conditions, order=None, limit=None, offset=0, escape=True):
        """Remove row(s) from table that match conditions, up to limit.

        Arguments:
          table:      string. Name of the table to delete.
          conditions: string/list/tuple (optional).
                      Where statements. Literal as string. AND'd if list/tuple.
                      THESE WILL NOT BE ESCAPED FOR YOU, EVER.
          order:      (nested) list/tuple (optional).
                      Defines sorting of table before updating, elements can be:
                        string: a field to order by (in default database order).
                        list/tuple of two elements:
                          1) string, field name to order by
                          2) bool, revserse; set this to True to reverse the order
          limit:      integer. Defines max number of rows to delete. Default: None.
          offset:     integer (optional). Number of rows to skip, requires limit.
          escape:     boolean. Defines whether table and field names should be
                      escaped. Set this to False if you want to make use of MySQL
                      functions on this query. Default True.

        Returns:
          sqlresult.ResultSet object.
        """
        field_escape = self.connection.EscapeField if escape else self.NoEscapeField
        return self._Execute(
            "delete from %s where %s %s %s"
            % (
                self._StringTable(table, field_escape),
                self._StringConditions(conditions, field_escape),
                self._StringOrder(order, field_escape),
                self._StringLimit(limit, offset),
            )
        )

    def Describe(self, table, field=""):
        """Describe table in database or field in table.

        Takes
          table: string. Name of the table to describe.
          field: string (optional). Field name to describe.

        Returns:
          sqlresult.ResultSet object.
        """
        return self._Execute(
            "DESC %s %s"
            % (
                self._StringTable(table, self.connection.EscapeField),
                self._StringFields(field, self.connection.EscapeField),
            )
        )

    def Execute(self, query):
        """Executes a raw query."""
        return self._Execute(query)

    def Insert(self, table, values, escape=True):
        """Insert new row into table.

        This method can also perform multi-row insert.
        By default, input strings are quoted, made safe to be inserted into MySQL
        and the Python None-object is translated to MySQL 'NULL'.

        Arguments:
          table:   string. Name of the table to insert into.
          values:  dictionary or list/tuple.
                   Dictionary for single inserts:
                   * keys:   field names
                   * values: field values
                   List of dictionaries for a multi-row insert:
                   * Each record as a single dictionary.
                   * Each dictionary should have the same keys (fields).
          escape:  boolean. Defines whether table names, fields and values should
                   be escaped. Set this to False if you want to make use of
                   MySQL functions on this query. Default True.

        Returns:
          sqlresult.ResultSet object.
        """
        if not values:
            raise ValueError("Must insert 1 or more value")
        field_escape = self.connection.EscapeField if escape else self.NoEscapeField
        literal = self.connection.EscapeLiteral if escape else str
        table = field_escape(table)
        if isinstance(values, dict):
            return self._Execute(
                "INSERT INTO %s SET %s"
                % (
                    table,
                    ", ".join(
                        "%s=%s"
                        % (self.connection.EscapeIdentifier(key), literal(value))
                        for key, value in values.items()
                    ),
                )
            )
        fields = list(values[0])
        if not fields or any(set(row) != set(fields) for row in values):
            raise ValueError("All insert rows must have the same nonempty fields")
        rows = ", ".join(
            "(%s)" % ", ".join(literal(row[key]) for key in fields) for row in values
        )
        return self._Execute(
            "INSERT INTO %s (%s) VALUES %s"
            % (
                table,
                ", ".join(self.connection.EscapeIdentifier(key) for key in fields),
                rows,
            )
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
        """Select fields from table that match the conditions, ordered and limited.

        Arguments:
          table:      string/list/tuple. Table(s) to select fields out of.
          fields:     string/list/tuple (optional). Fields to select. Default '*'.
                      As string, single field name. (autoquoted)
                      As list/tuple, one field name per element. (autoquoted)
                      If the fielname itself is supplied as a tuple,
                      `field` as `name' will be returned where name is the second
                      item in the tuple. (autoquoted)
          conditions: string/list/tuple (optional). SQL 'where' statement.
                      Literal as string. AND'd if list/tuple.
                      THESE WILL NOT BE ESCAPED FOR YOU, EVER.
          order:      (nested) list/tuple (optional).
                      Defines sorting of table before updating, elements can be:
                        string: a field to order by (in default database order).
                        list/tuple of two elements:
                          1) string, field name to order by
                          2) bool, revserse; set this to True to reverse the order
          group:      str (optional). Field name or function to group result by.
          limit:      integer (optional). Defines output size in rows.
          offset:     integer (optional). Number of rows to skip, requires limit.
          escape:     boolean. Defines whether table and field names should be
                      escaped. Set this to False if you want to make use of MySQL
                      functions on this query. Default True.
          totalcount: boolean. If this is set to True, queries with a LIMIT applied
                      will have the full number of matching rows on
                      the affected_rows attribute of the resultset.
          distinct:   bool (optional). Performs a DISTINCT query if set to True.

        Returns:
          sqlresult.ResultSet object.
        """
        field_escape = self.connection.EscapeField if escape else self.NoEscapeField
        query = self._SelectQuery(table, fields, conditions, group, escape, distinct)
        return self.ExecuteSelect(
            query,
            self._StringOrder(order, field_escape),
            self._StringLimit(limit, offset),
            totalcount,
        )

    def ExecuteSelect(self, query, order="", limit="", totalcount=False):
        """Execute a SELECT with optional unlimited row count in this transaction."""
        if totalcount and limit:
            query = "SELECT SQL_CALC_FOUND_ROWS " + query[len("SELECT ") :]
        result = self._Execute(f"{query} {order} {limit}")
        if totalcount and limit:
            result.affected = self._Execute("SELECT FOUND_ROWS()")[0][0]
        return result

    def AgeSeconds(self, field):
        return (
            "TIME_TO_SEC(TIMEDIFF(UTC_TIMESTAMP(), %s))"
            % self.connection.EscapeField(field)
        )

    def SelectTables(self, contains=None, exact=False):
        """Returns table names from the current database.

        Arguments
          % contains: str ~~ ''
            A substring required to be present in all returned table names.
          % exact: bool ~~ False
            Flags whether the string given in contains should be the exact name.

        Returns:
          set: tables names that match the filter.
        """
        if contains:
            pattern = contains if exact else "%" + contains + "%"
            result = self._Execute(
                "SHOW TABLES LIKE %s" % self.connection.EscapeLiteral(pattern)
            )
        else:
            result = self._Execute("SHOW TABLES")
        if not result:
            return set()
        return set(result[result.fieldnames[0]])

    def Truncate(self, table):
        """Truncate table in database, reducing it to 0 rows.

        Arguments:
          table: string, name of the table to truncate.

        Returns:
          sqlresult.ResultSet object.
        """
        return self._Execute(
            "TRUNCATE %s" % (self._StringTable(table, self.connection.EscapeField))
        )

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
        """Updates table records to the new values where conditions are met.

        Arguments:
          table:      string. Name of table to update values in.
          values:     dictionary. Key for fieldname, value for content (autoquoted).
          conditions: string/list/tuple.
                      Where statements. Literal as string. AND'd if list/tuple.
                      THESE WILL NOT BE ESCAPED FOR YOU, EVER.
          order:      (nested) list/tuple (optional).
                      Defines sorting of table before updating, elements can be:
                        string: a field to order by (in default database order).
                        list/tuple of two elements:
                          1) string, field name to order by
                          2) bool, revserse; set this to True to reverse the order
          limit:      integer (optional). Defines max rows to update.
                      Default value for this is None, meaning no limit.
          offset:     integer (optional). Number of rows to skip, requires limit.
          escape:     boolean. Defines whether table names, fields and values should
                      be escaped. Set this to False if you want to make use of
                      MySQL functions on this query. Default True.

        Returns:
          sqlresult.ResultSet object.
        """
        if not values:
            raise ValueError("Must update 1 or more value")
        field_escape = self.connection.EscapeField if escape else self.NoEscapeField
        literal = self.connection.EscapeLiteral if escape else str
        return self._Execute(
            "UPDATE %s SET %s WHERE %s %s %s"
            % (
                self._StringTable(table, field_escape),
                ", ".join(
                    "{}={}".format(
                        self.connection.EscapeIdentifier(key), literal(value)
                    )
                    for key, value in values.items()
                ),
                self._StringConditions(conditions, field_escape),
                self._StringOrder(order, field_escape),
                self._StringLimit(limit, offset),
            )
        )

    def _ProcessWarnings(self, resultset):
        """Updates messages attribute with warnings given by the MySQL server."""
        db_warnings = self.connection.ShowWarnings()
        if db_warnings:
            # This is done in two loops in case Warnings are set to raise exceptions.
            for warning in db_warnings:
                self.connection.logger.warning(
                    "%d: %s\nQuery: %s", warning[1], warning[2], resultset.query
                )
                resultset.warnings.append(warning)
            for warning in db_warnings:
                warnings.warn(warning[-1], self.Warning, 3)

    DatabaseError = pymysql.DatabaseError
    DataError = pymysql.DataError
    Error = pymysql.Error
    IntegrityError = pymysql.IntegrityError
    InterfaceError = pymysql.InterfaceError
    InternalError = pymysql.InternalError
    NotSupportedError = pymysql.NotSupportedError
    OperationalError = pymysql.OperationalError
    ProgrammingError = pymysql.ProgrammingError
    Warning = pymysql.Warning
