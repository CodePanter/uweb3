#!/usr/bin/python3
"""Request-local memory connector."""

__author__ = "Jan Klopper (janunderdark.nl)"
__version__ = 0.1

from . import Connector


class Memory(Connector):
    """Keep the legacy request tuple interface; data belongs to this instance."""

    PERSISTENT = False

    def __init__(self, config, options, request, debug=False):
        self.debug = debug
        self.DATA = {}
        self.connection = (request,)

    def Rollback(self):
        """Memory has no transaction or rollback snapshot."""
        raise NotImplementedError

    def Disconnect(self):
        """Discard request references and clear the instance's data in place."""
        if self.__dict__.pop("connection", None) is not None and self.debug:
            print("%s closed connection to Memory store, destroying data" % self.Name())
        self.DATA.clear()
