#!/usr/bin/python3
"""MongoDB connector."""

__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.1

from . import Connector


class Mongo(Connector):
    """Reuse the MongoClient and its pool for the worker lifetime."""

    PERSISTENT = True
    # PyMongo requires explicit close outside a destructor.
    FINALIZE = False

    def __init__(self, config, options, request, debug=False):
        self.debug = debug
        self.options = dict(options.get(self.Name(), {}))
        client = None
        try:
            from pymongo import MongoClient

            kwargs = {
                "host": self.options.get("host", "localhost"),
                "port": int(self.options.get("port", 27017)),
            }
            for option, driver_option in (
                ("user", "username"),
                ("password", "password"),
                ("authsource", "authSource"),
                ("authmechanism", "authMechanism"),
            ):
                if self.options.get(option) is not None:
                    kwargs[driver_option] = self.options[option]
            # Preserve the client's normal lazy connection behavior.
            client = MongoClient(**kwargs)
            database = self.options.get("database")
            self.connection = client[database] if database is not None else client
            self._client = client
        except Exception as e:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            raise ConnectionError(
                f'Connection to "{self.Name()}" failed ({type(e).__name__})'
            ) from e

    def Rollback(self):
        """No implicit cross-operation MongoDB transaction is active."""
        raise NotImplementedError

    def Disconnect(self):
        """Close the owning client, not the database handle."""
        self.__dict__.pop("connection", None)
        client = self.__dict__.pop("_client", None)
        if client is not None:
            if self.debug:
                print(
                    "%s closed connection to: %r"
                    % (self.Name(), self.options.get("database", "Unspecified"))
                )
            client.close()
