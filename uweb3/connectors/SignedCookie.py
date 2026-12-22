#!/usr/bin/python3
"""The request-scoped connector for signed client-side cookies."""

__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.2

import os
import stat
import warnings
from base64 import b64encode
from contextlib import contextmanager

from . import Connector
from ..libs.sqltalk import safe_cookie


class SignedCookie(Connector):
    """Connect a request to its cookie mapping and the application's secret.

    The secret belongs to the application configuration, not the request.
    Only the request-local connector is discarded at the end of a request.
    """

    PERSISTENT = False

    def __init__(self, config, options, request, debug=False):
        self.debug = debug
        self.options, self.secure_cookie_secret = self._LoadSecret(config, options)
        self.connection = safe_cookie.Connect(
            request, request.vars["cookie"], self.secure_cookie_secret, debug=debug
        )

    @classmethod
    def _ReadOptions(cls, config, options):
        """Refresh settings from disk when a SettingsManager is available."""
        if config is not None:
            config.Read()
            options = config.options
        return options.get(cls.Name(), {})

    @staticmethod
    def _ValidateSecret(secret):
        """Fail closed on an invalid configured key; never replace it silently."""
        if not isinstance(secret, (str, bytes)) or not secret.strip():
            raise ValueError("SignedCookie requires a non-empty signing secret")
        return secret

    @classmethod
    def _LoadSecret(cls, config, options):
        section = cls._ReadOptions(config, options)
        if "secret" in section:
            return section, cls._ValidateSecret(section["secret"])

        if config is None:
            raise ValueError(
                "Configure a SignedCookie secret or supply a SettingsManager"
            )

        # SettingsManager writes by atomic replacement. Lock a stable sibling
        # file, rather than the INI inode that will be replaced by the writer.
        # This serializes first-use provisioning by multiple uWeb3 workers.
        with cls._ProvisioningLock(config.file_location):
            section = cls._ReadOptions(config, options)
            if "secret" in section:
                return section, cls._ValidateSecret(section["secret"])

            if os.stat(config.file_location).st_mode & stat.S_IROTH:
                warnings.warn(
                    "SignedCookie is provisioning a secret in a world-readable "
                    "configuration file; restrict its permissions",
                    RuntimeWarning,
                    stacklevel=2,
                )

            config.Create(cls.Name(), "secret", cls.GenerateNewKey())
            # Never use an independently generated/ephemeral key if persistence
            # failed. Use the actual persisted configuration after the write.
            section = cls._ReadOptions(config, options)
            if "secret" not in section:
                raise RuntimeError("SignedCookie secret was not persisted")
            return section, cls._ValidateSecret(section["secret"])

    @staticmethod
    @contextmanager
    def _ProvisioningLock(filename):
        """Serialize automatic secret generation on POSIX systems.

        Other writers of the INI file need their own shared locking protocol.
        The lock file is deliberately retained; unlinking it could let two
        workers acquire locks on different inodes.
        """
        try:
            import fcntl
        except ImportError:
            raise RuntimeError(
                "Configure the SignedCookie secret explicitly on "
                "platforms without POSIX file locking"
            )

        lock_name = os.path.realpath(filename) + ".signedcookie.lock"
        flags = os.O_WRONLY | os.O_CREAT
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(lock_name, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(
                    "SignedCookie provisioning lock must be a regular file"
                )
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def Rollback(self):
        self.connection.rollback()

    def Disconnect(self):
        """Release connector-owned references without changing browser cookies."""
        connection = self.__dict__.pop("connection", None)
        if connection is not None:
            connection.rollback()
        self.__dict__.pop("options", None)
        self.__dict__.pop("secure_cookie_secret", None)

    @staticmethod
    def GenerateNewKey(length=128):
        """Generate an INI-compatible random secret (length is random bytes)."""
        if type(length) is not int or length < 32:
            raise ValueError("Generate at least 32 random bytes for a signing secret")
        return b64encode(os.urandom(length)).decode("ascii")
