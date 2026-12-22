#!/usr/bin/python3
"""This file contains all the connectionManager classes that interact with
databases, restfull apis, secure cookies, config files etc."""

__author__ = "Jan Klopper (janunderdark.nl)"
__version__ = 0.2

import sys
import logging

import uweb3

from .connectors import SignedCookie, Mysql, Mongo, Sqlite, SqlAlchemy


class ConnectionError(Exception):
    """Error class thrown when the underlying connectors thrown an error on
    connecting."""


class ConnectionManager:
    """This is the connection manager object that is handled by all Model Objects.
    It finds out which connection was requested by looking at the call stack, and
    figuring out what database type the model class calling it belongs to.

    Persistent connectors are reused; request-scoped connectors are released
    between requests. Transaction semantics remain the responsibility of each
    underlying connector.
    """

    DEFAULTCONNECTIONMANAGER = None

    def __init__(self, config, options, debug, requestdepth=3, requestmaxdept=100):
        """Initializes the ConnectionManager

        Arguments:
         % config: reference to config parser
         config instance
         % options: reference to config parsers dict
         options for the various settings provided in the config
         % debug: bool, Optional defaults to False
         Outputs extra debugging information if set to True
         % requestdept: int, indicates how many stack layers we should start at
         lookin up the stack to find our request object. Optional defaults to 2.
         % requestdept: int, requestmaxdepth indicates how many stack layers at
         maximum we should start at lookin up the stack to find our request object.
         Optional defaults to 100.

        """
        self.__connectors = {}  # classes
        self.__connections = {}  # instances
        self.__connection_requests = {}  # owners of non-persistent connectors
        self._request = None
        self._explicit_request_lifecycle = False
        self.config = config
        self.options = options
        self.debug = debug
        self.LoadDefaultConnectors()
        self.requestdepth = requestdepth
        self.requestmaxdepth = requestmaxdept

    def LoadDefaultConnectors(self):
        """Populates the list of Connectors with the default available connectors"""
        self.RegisterConnector(SignedCookie)
        self.RegisterConnector(Mysql, True)
        self.RegisterConnector(Sqlite)
        self.RegisterConnector(Mongo)
        self.RegisterConnector(SqlAlchemy)

    def RegisterConnector(self, handler, default=False):
        """Make the ConnectonManager aware of a new type of connector.

        Arguments:
          % handler: class
          Reference to the class that will handle the connections
          % default: bool, Optional defaults to False
          Should this Connector be considers the default connector?
        """
        if default:
            self.DEFAULTCONNECTIONMANAGER = handler.Name()
        self.__connectors[handler.Name()] = handler

    def RelevantConnection(self, level=2):
        """Returns the relevant database connection dependant on the caller model
        class.

        If the caller model cannot be determined, the 'relational' database
        connection is returned as a fallback method.

        Level indicates how many stack layers we should go up to find the current
        caller_class which indicates our connector type. Defaults to 2.

        When no connection can be found or made due to a missing request from this
        context a TypeError will be raised.

        When no connection can be found or made Due to a missing connector class a
        TypeError will be raised.
        """
        # Figure out caller type or instance
        # pylint: disable=W0212
        # TODO use inspect module instead, and iterate over frames
        caller_locals = sys._getframe(level).f_locals
        # pylint: enable=W0212
        # Caller might be a Class or Class instance
        if "self" in caller_locals:
            caller_cls = type(caller_locals["self"])
        else:
            caller_cls = caller_locals.get("cls", type)
        # Decide the type of connection to return for this caller
        con_type = (
            caller_cls._CONNECTOR
            if hasattr(caller_cls, "_CONNECTOR")
            else self.DEFAULTCONNECTIONMANAGER
        )
        connector = self.__connections.get(con_type)
        request = None
        if connector is not None:
            persistent = getattr(connector, "PERSISTENT", True)
            if not persistent:
                # Even callers using the legacy stack-based request lookup must
                # never be given a request-scoped connector owned by another request.
                request = self.request
                if self.__connection_requests.get(con_type) is not request:
                    self._Disconnect(con_type)
                    connector = None
            if connector is not None:
                if hasattr(connector, "connection"):
                    return connector.connection
                self._Disconnect(con_type)

        try:
            handler = self.__connectors[con_type]
        except KeyError:
            raise TypeError(
                "No connector for: {!r}, available: {!r}".format(
                    con_type, self.__connectors
                )
            ) from None

        if request is None:
            request = self.request
        # Publish only a successfully constructed connector with a connection.
        connector = handler(self.config, self.options, request, self.debug)
        connection = connector.connection
        self.__connections[con_type] = connector
        if not getattr(connector, "PERSISTENT", True):
            self.__connection_requests[con_type] = request
        return connection

    def BeginRequest(self, request):
        """Bind the current request and discard abandoned request connections.

        Repeated acquisition by PageMakers for the same request is harmless.
        Only one request may be active per manager (serial worker processes).
        """
        if request is None:
            raise ValueError("BeginRequest requires a request")
        self._explicit_request_lifecycle = True
        if self._request is request:
            return
        self.PostRequest()
        self._request = request

    @property
    def request(self):
        """Returns the explicitly bound request, or the legacy stack lookup.

        When no connection can be found or made due to a missing request from this
        context a TypeError will be raised.
        """
        if self._explicit_request_lifecycle:
            if self._request is None:
                raise TypeError("No active request; call BeginRequest first")
            return self._request

        requestdepth = self.requestdepth
        while requestdepth < self.requestmaxdepth:
            try:
                parent = sys._getframe(requestdepth).f_locals["self"]
                if isinstance(parent, uweb3.PageMaker) and hasattr(parent, "req"):
                    return parent.req
            except (KeyError, AttributeError, ValueError):
                pass
            requestdepth = requestdepth + 1
        raise TypeError(
            'No request could be found in call Stack or no "model" connections are present.'
        )

    def __enter__(self):
        """Proxies the transaction to the underlying relevant connection."""
        return self.RelevantConnection().__enter__()

    def __exit__(self, *args):
        """Proxies the transaction to the underlying relevant connection."""
        return self.RelevantConnection().__exit__(*args)

    def __getattr__(self, attribute):
        if attribute.startswith("__"):
            raise AttributeError(attribute)
        return getattr(self.RelevantConnection(), attribute)

    def RollbackAll(self):
        """Performs a rollback on all connectors with pending commits."""
        if self.debug:
            print("Rolling back uncommited transaction on all connectors.")
        for classname in self.__connections:
            try:
                self.__connections[classname].Rollback()
            except NotImplementedError:
                pass

    def _Disconnect(self, name):
        """Evict the connector before attempting its cleanup."""
        connector = self.__connections.pop(name, None)
        self.__connection_requests.pop(name, None)
        if connector is None:
            return
        try:
            connector.Disconnect()
        except NotImplementedError:
            pass
        except Exception:
            # One failing connector must not prevent eviction of the others.
            logging.getLogger(__name__).exception(
                "Failed to disconnect connector %s", name
            )

    def PostRequest(self, request=None):
        """Release non-persistent connectors and the active request.

        If a request is provided, ignore cleanup from an older PageMaker.
        The optional argument keeps existing PostRequest() callers compatible.
        """
        if (
            request is not None
            and self._explicit_request_lifecycle
            and self._request is not request
        ):
            return
        self._request = None
        for name, connector in list(self.__connections.items()):
            if not getattr(connector, "PERSISTENT", True):
                self._Disconnect(name)
                continue
            # Legacy connectors need not implement this hook. Persistent drivers
            # can discard request-local resources without replacing their pool.
            cleanup = getattr(type(connector), "PostRequest", None)
            if cleanup is not None:
                try:
                    cleanup(connector)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Failed to reset connector %s", name
                    )
                    self._Disconnect(name)

    def DisconnectAll(self):
        """Close all currently instantiated connectors, for worker shutdown."""
        self._request = None
        for name in list(self.__connections):
            self._Disconnect(name)

    def __iter__(self):
        """Pass tru to the Relevant connection as an Iterable, so variable unpacking
        can be used by the consuming class. This is used in the SecureCookie Model
        class."""
        return iter(self.RelevantConnection())

    def __del__(self):
        """Best-effort cleanup at destruction; explicit shutdown is preferable."""
        try:
            for name, connector in list(
                self.__dict__.get("_ConnectionManager__connections", {}).items()
            ):
                # MongoClient.close() must not run from __del__; use explicit shutdown.
                if getattr(type(connector), "FINALIZE", True):
                    self._Disconnect(name)
        except Exception:
            # Destructors can run after module globals have been torn down.
            pass
