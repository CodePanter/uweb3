#!/usr/bin/python3
"""This file contains the connector for Mysql."""

__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.1

from . import Connector


class Mysql(Connector):
    """Adds MySQL support to connection manager object."""

    PERSISTENT = True

    def __init__(self, config, options, request, debug=False):
        """Returns a MySQL database connection."""
        self.debug = debug
        self.options = {
            "host": "localhost",
            "user": None,
            "password": None,
            "database": "",
        }
        try:
            from ..libs.sqltalk import mysql

            try:
                self.options = dict(options[self.Name()])
            except KeyError:
                pass
            self.connection = mysql.Connect(
                host=self.options.get("host", "localhost"),
                user=self.options.get("user"),
                passwd=self.options.get("password"),
                db=self.options.get("database"),
                charset=self.options.get("charset", "utf8mb4"),
                ssl=self.SSLConfig(),
                debug=self.debug,
            )
        except Exception as e:
            raise ConnectionError(
                'Connection to "%s" of type "%s" resulted in: %r'
                % (self.Name(), type(self), e)
            ) from e

    def SSLConfig(self):
        ssl = None
        if any(
            (
                self.options.get("ssl_ca"),
                self.options.get("ssl_key"),
                self.options.get("ssl_cert"),
            )
        ):
            ssl = {
                "ca": self.options.get("ssl_ca"),
                "capath": self.options.get("ssl_capath"),
                "check_hostname": self.options.get("ssl_check_hostname"),
            }
            if "ssl_cipher" in self.options:
                ssl["cipher"] = self.options.get("ssl_cipher")
            if "ssl_cert" in self.options:
                ssl["key"] = (self.options.get("ssl_key"),)
                ssl["cert"] = self.options.get("ssl_cert")
        return ssl

    def Rollback(self):
        if self.debug:
            print("Rolling back transaction on Mysql connector")
        return self.connection.rollback()

    def Disconnect(self):
        """Closes the MySQL connection."""
        if self.debug:
            print(
                "%s closed connection to: %r"
                % (self.Name(), self.options.get("database"))
            )
        connection = self.__dict__.pop("connection", None)
        if connection is not None:
            connection.close()
