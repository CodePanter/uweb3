#!/usr/bin/python3
"""SQLAlchemy connector."""

__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.1

from . import Connector


class SqlAlchemy(Connector):
    """Keep an Engine for the worker, but a Session for only one request."""

    PERSISTENT = True

    def __init__(self, config, options, request, debug=False):
        self.debug = debug
        self._disconnected = False
        self.options = dict(options.get(self.Name(), {}))
        try:
            from sqlalchemy.orm import sessionmaker

            self._session_factory = sessionmaker(
                bind=self.engine(), expire_on_commit=False
            )
            self._session = self._session_factory()
        except Exception as e:
            try:
                self.Disconnect()
            except Exception:
                pass
            raise ConnectionError(
                f'Connection to "{self.Name()}" failed ({type(e).__name__})'
            ) from e

    def engine(self):
        """Return the retained Engine, constructing it on initial acquisition."""
        if self._disconnected:
            raise RuntimeError("SQLAlchemy connector is disconnected")
        if "_engine" not in self.__dict__:
            from sqlalchemy import create_engine
            from sqlalchemy.engine.url import URL

            settings = dict(
                drivername=self.options.get("driver", "mysql"),
                username=self.options.get("user"),
                password=self.options.get("password"),
                host=self.options.get("host", "localhost"),
                port=int(self.options["port"]) if self.options.get("port") else None,
                database=self.options.get("database", ""),
                query={"charset": self.options.get("charset", "utf8")},
            )
            # URL.create is the modern API; the URL constructor supports 1.3.
            url = URL.create(**settings) if hasattr(URL, "create") else URL(**settings)
            self._engine = create_engine(url, pool_size=5, max_overflow=0)
        return self._engine

    @property
    def connection(self):
        """Return the request's Session, recreating it after request cleanup."""
        if "_session_factory" not in self.__dict__:
            raise AttributeError("SQLAlchemy connector is disconnected")
        if "_session" not in self.__dict__:
            self._session = self._session_factory()
        return self._session

    def Rollback(self):
        session = self.__dict__.get("_session")
        if session is not None:
            return session.rollback()

    def PostRequest(self):
        """Close/discard the Session; its pooled connections are returned."""
        session = self.__dict__.pop("_session", None)
        if session is not None:
            session.close()

    def Disconnect(self):
        """Close the Session and dispose the Engine at worker shutdown."""
        self._disconnected = True
        self.__dict__.pop("_session_factory", None)
        engine = self.__dict__.pop("_engine", None)
        try:
            self.PostRequest()
        finally:
            if engine is not None:
                engine.dispose()
