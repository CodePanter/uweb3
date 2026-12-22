#!/usr/bin/python3
"""This file contains the connector for Sqlite."""

__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.1

from . import Connector


class Sqlite(Connector):
    """Adds SQLite support to connection manager object."""

    PERSISTENT = True

    def __init__(self, config, options, request, debug=False):
        """Returns a SQLite database connection.

        The connector's name selects the configuration section, which must
        specify a database filename (or an explicit SQLite special filename).
        Relative filenames are passed through to SQLTalk as before.
        """
        self.debug = debug
        try:
            from ..libs.sqltalk import sqlite

            self.options = dict(options[self.Name()])
            if self.options.get("database") is None:
                raise ValueError("Missing database filename")
            self.connection = sqlite.Connect(self.options["database"])
        except Exception as e:
            raise ConnectionError(
                'Connection to "%s" of type "%s" resulted in: %r'
                % (self.Name(), type(self), e)
            ) from e

    def Rollback(self):
        """Rolls back any uncommitted transactions."""
        if self.debug:
            print("Rolling back transaction on Sqlite connector")
        return self.connection.rollback()

    def Disconnect(self):
        """Closes the SQLite connection."""
        connection = self.__dict__.pop("connection", None)
        if connection is not None:
            if self.debug:
                print(
                    "%s closed connection to: %r"
                    % (self.Name(), self.options.get("database"))
                )
            connection.close()
