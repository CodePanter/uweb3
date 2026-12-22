#!/usr/bin/python3
"""This module implements the Connection class, which sets up a connection to
a MySQL database. From this connection, cursor objects can be created, which
use the escaping and character encoding facilities offered by the connection.
"""

__author__ = ("Elmer de Looff <elmer@underdark.nl>", "Jan Klopper <jan@underdark.nl>")
__version__ = "0.17"

# Standard modules
import pymysql
import logging
import threading
import weakref

# Application specific modules
from pymysql import constants
from pymysql import converters
from . import cursor
from ..escaping import (
    Escaping,
    ValidateLiteral,
    EscapeValues as EscapeLegacyValues,
)
from .. import sqlresult


class Connection(Escaping, pymysql.connections.Connection):
    """MySQL Database Connection Object"""

    def __init__(self, user, passwd, *args, **kwargs):
        """Create a connection to the database. It is strongly recommended
        that you only use keyword parameters. Consult the MySQL C API
        documentation for more information.

        Arguments:
          user:               string, user to connect as.
          passwd:             string, password to use.
          db:                 string, database to use. Default same as user.
          host:               string, host to connect to. Default 'localhost'.
          port:               integer, TCP/IP port to connect to.
          unix_socket:        string, location of unix_socket to use.
          conv:               conversion dictionary, see converters module.
          connect_timeout:    number of seconds to wait before the connection
                              attempt fails.
          compress:           bool, enable compression. Not supported by PyMySQL.
          named_pipe:         if set, a named pipe is used to connect Not supported
                              by PyMySQL.
          init_command:       command which is run once the connection is created
          read_default_file:  file from which default client values are read
          read_default_group: configuration group to use from the default file
          use_unicode:        If True, text-like columns are returned as unicode
                              objects using the connection's character set.
                              Otherwise, text-like columns are returned as strings.
                              Columns are returned as normal strings. Unicode
                              objects will always be encoded to the connection's
                              character set regardless of this setting.
          charset:            If supplied, the connection character set will be
                              changed to this character set (MySQL-4.1 and newer).
                              Defaults to utf8mb4; use_unicode defaults to True.
          sql_mode:           If supplied, the session SQL mode will be changed to
                              this setting (MySQL-4.1 and newer). For more details
                              and legal values, see the MySQL documentation.
          client_flag:        integer, flags to use or 0.
                              (see MySQL docs or constants/CLIENTS.py)
          ssl:                dictionary or mapping, contains SSL connection
                              parameters; see the MySQL documentation for more
                              details (mysql_ssl_set()).  If this is set, and the
                              client does not support SSL, NotSupportedError will
                              be raised.
          local_infile:       bool, True enables LOAD LOCAL INFILE, False disables.
                              Default False

        There are a number of undocumented, non-standard arguments. See the
        documentation for the MySQL C API for some hints on what they do.
        """
        # Counters, transaction lock & timer
        self.counter_transactions = 0
        self.counter_queries = 0
        self.queries = []
        self.transaction_timer = None
        self.lock = threading.Lock()

        # PyMySQL connect args mapping
        kwargs["user"] = user
        kwargs["passwd"] = passwd
        kwargs["host"] = kwargs.get("host", "localhost")
        kwargs["db"] = kwargs.get("db", user)
        if "compress" in kwargs:
            raise self.NotSupportedError("PyMySQL doesn't support compression.")
        if "named_pipe" in kwargs:
            raise self.NotSupportedError("PyMySQL doesn't support named pipes.")
        self.logger = logging.getLogger("mysql_%s" % kwargs["db"])
        if kwargs.pop("debug", False):
            self.debug = True
            self.logger.setLevel(logging.DEBUG)
        else:
            self.debug = False
            self.logger.setLevel(logging.WARNING)

        if kwargs.pop("disable_log", False):
            self.logger.disabled = True

        autocommit = kwargs.pop("autocommit", None)
        kwargs["charset"] = kwargs.get("charset") or "utf8mb4"
        kwargs.setdefault("use_unicode", True)
        sql_mode = kwargs.pop("sql_mode", None)

        # The following voodoo is necessary to avoid double references that would
        # prevent a connection object from being finalized and collected properly.
        db = weakref.proxy(self)

        # def _GetUnicodeLiteral():
        #   def UnicodeLiteral(u_string, _dummy=None):
        #     """Returns the SQL (safe) literal for the given unicode object."""
        #     return db.EscapeValues(u_string.encode(db.charset))
        #   return UnicodeLiteral

        def _GetStringDecoder():
            def StringDecoder(string):
                """Returns the unicode codepoints for an encoded bytestream."""
                return string.decode(db.encoding)

            return StringDecoder

        encoders = {}
        converts = {}
        conversions = converters.conversions
        self.string_decoder = _GetStringDecoder()

        for key, value in conversions.items():
            if not isinstance(key, int):
                encoders[key] = value
            else:
                if isinstance(value, list):
                    converts[key] = value[:]
                else:
                    converts[key] = value
        kwargs.setdefault("conv", {}).update(converts)

        # Do not implicitly opt into multi-statements. Explicit client_flag
        # options remain available to callers that require them.
        if autocommit is not None:
            kwargs["autocommit"] = autocommit

        # Done redefining variables for initialization. Engage PyMySQL!
        super().__init__(*args, **kwargs)
        self.encoders = encoders
        # self.encoders[unicode] = self.unicode_literal = _GetUnicodeLiteral()
        self.converter = conversions

        if sql_mode:
            self.SetSqlMode(sql_mode)

        self.transactional = bool(
            self.server_capabilities & constants.CLIENT.TRANSACTIONS
        )
        self._commit_on_exit = True
        self.autocommit_mode = None
        if autocommit is not None:
            self.autocommit_mode = autocommit
        else:
            self.autocommit_mode = not self.transactional

    def __enter__(self):
        """Refresh the connection and return a cursor, starting a transaction."""
        if not self.lock.acquire(False):
            raise self.OperationalError(
                "A transaction is already open for this connection."
            )
        try:
            self.counter_transactions += 1
            del self.queries[:]
            self._SetAutocommitState(self.autocommit_mode)
            self.StartTransactionTimer()
            return cursor.Cursor(self)
        except BaseException:
            self.ResetTransactionTimer()
            self.lock.release()
            raise

    def __exit__(self, exc_type, exc_value, _exc_traceback):
        """Commit on success, roll back on failure, always release the lock."""
        try:
            self.ResetTransactionTimer()
            if exc_type:
                self.rollback()
                if self.debug:
                    self.logger.debug(
                        "Transaction rolled back.",
                        exc_info=(exc_type, exc_value, _exc_traceback),
                    )
            elif self._commit_on_exit:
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
                if self.debug:
                    self.logger.debug("Transaction committed.")
        finally:
            self.lock.release()

    def SetAutoCommit(self, value):
        """Control automatic commits at SQLTalk cursor context boundaries."""
        if not value:
            if not self.transactional:
                raise self.OperationalError("Server does not support transactions")
            self._SetAutocommitState(False)
        self._commit_on_exit = bool(value)

    def commit(self):
        super().commit()
        del self.queries[:]

    def rollback(self):
        super().rollback()
        if self.debug:
            self.logger.exception(
                "The transaction was rolled back. "
                "Server: %s\nQueries in transaction (last one triggered):\n\n%s",
                self.get_host_info(),
                "\n\n".join(self.queries),
            )

    def CurrentDatabase(self):
        """Return the name of the currently used database"""
        return self.Query("SELECT DATABASE()")[0]

    def EscapeLiteral(self, value):
        """Quote one SQL value using the active driver's escaping rules."""
        ValidateLiteral(value)
        return self._EscapeDriverValue(value)

    def _EscapeDriverValue(self, value):
        return self.escape(value, self.encoders)

    def EscapeValues(self, obj):
        """Preserve legacy driver converter behavior, including nested containers."""
        return EscapeLegacyValues(obj, self._EscapeDriverValue)

    def Info(self):
        """Returns a dictionary of MySQL server info and current active database.

        Returns
          dictionary: keys: 'db', 'charset', 'server', 'debug', 'autocommit',
                            'querycount', 'transactioncount'
        """
        return {
            "db": self.CurrentDatabase(),
            "charset": self._GetCharacterSet(),
            "server": self.ServerInfo(),
            "debug": self.debug,
            "autocommit": self.autocommit_mode,
            "querycount": self.counter_queries,
            "transactioncount": self.counter_transactions,
        }

    def Query(self, query_string, cur=None):
        self.counter_queries += 1
        if cur is None:
            cur = cursor.Cursor(self)
        cur.execute(query_string)
        stored_result = cur.fetchall()
        if stored_result:
            fields = list(stored_result[0])
        else:
            fields = [field[0] for field in (cur.description or ())]
        return sqlresult.ResultSet(
            affected=self.affected_rows(),
            charset=self.charset,
            fields=fields,
            insertid=self.insert_id(),
            query=(
                query_string.decode(self.encoding, "replace")
                if isinstance(query_string, bytes)
                else query_string
            ),
            result=stored_result,
        )

    def ServerInfo(self):
        """Returns a mysql specific set of server information"""
        return self.get_server_info()

    def SetSqlMode(self, sql_mode):
        """Set the connection sql_mode. See MySQL documentation for legal values."""
        self.Query("SET SESSION sql_mode=%s" % self.EscapeLiteral(sql_mode))

    def ShowWarnings(self):
        """Return detailed information about warnings as a sequence of tuples of
        (Level, Code, Message)."""
        return self.Query("SHOW WARNINGS")

    def StartTransactionTimer(self, delay=60):
        """Writes a warning to the log if the transaction is open too long.

        N.B. The timer is only set when the connection is in debug mode. Calling
        this method on a non-debug connection will do nothing.
        """

        def Warn(caller, delay=delay):
            self.logger.warning("Transaction open for more than %s seconds.", delay)

        if self.debug:
            self.transaction_timer = threading.Timer(delay, Warn)
            self.transaction_timer.daemon = True
            self.transaction_timer.start()

    def ResetTransactionTimer(self):
        """Resets any existing transaction timer."""
        if self.transaction_timer:
            self.transaction_timer.cancel()
            self.transaction_timer = None

    def _GetAutocommitState(self):
        """This returns the current setting for autocommiting transactions."""
        return self.autocommit_mode

    def _GetCharacterSet(self):
        """This configures the character set used by this connection.

        Character sets should be specified as known and supported by MySQL.
        """
        return self.charset

    def _SetAutocommitState(self, state):
        """This sets the autocommit mode on the connection.

        This is False by default if the database supports transactions."""
        self.ping(reconnect=True)
        super().autocommit(state)
        self.autocommit_mode = state

    def _SetCharacterSet(self, charset):
        """This sets the character set, refer to _GetCharacterSet for doc."""
        if charset != self.charset:
            driver = super()
            if hasattr(driver, "set_character_set"):
                driver.set_character_set(charset)
            else:
                driver.set_charset(charset)

    # Error classes taken from PyMySQL
    Error = pymysql.Error
    InterfaceError = pymysql.InterfaceError
    DatabaseError = pymysql.DatabaseError
    DataError = pymysql.DataError
    OperationalError = pymysql.OperationalError
    IntegrityError = pymysql.err.IntegrityError
    InternalError = pymysql.InternalError
    ProgrammingError = pymysql.ProgrammingError
    NotSupportedError = pymysql.NotSupportedError
    Warning = pymysql.Warning
