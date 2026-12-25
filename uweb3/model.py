#!/usr/bin/python3
"""uWeb3 model base classes."""

# Standard modules
import base64
import configparser
import copy
import datetime
import email.utils
import os
import sys
import hmac
import json
import stat
import sqlite3
import tempfile
import time


class Error(Exception):
    """Superclass used for inheritance and external exception handling."""


class DatabaseError(Error):
    """Superclass for errors returned by the database backend."""


class CurrentlyWorking(Error):
    """Caching error"""


class BadFieldError(DatabaseError):
    """A field in the record could not be written to the database."""


class AlreadyExistError(Error):
    """The resource already exists, and cannot be created twice."""


class NotExistError(Error):
    """The requested or provided resource doesn't exist or isn't accessible."""


class PermissionError(Error):
    """The entity has insufficient rights to access the resource."""


class TransactionMixin:
    @classmethod
    def autocommit(cls, connection, value):
        # MySQL separates SQLTalk's context policy from driver autocommit.
        try:
            setter = connection.SetAutoCommit
        except AttributeError:
            setter = connection.autocommit
        return setter(value)

    @classmethod
    def commit(cls, connection):
        return connection.commit()

    @classmethod
    def rollback(cls, connection):
        return connection.rollback()


def _IsBadFieldError(error):
    if error.args and error.args[0] == 1054:
        return True
    if isinstance(error, sqlite3.OperationalError):
        message = str(error).lower()
        return message.startswith("no such column:") or (
            message.startswith("table ") and " has no column named " in message
        )
    return False


class SettingsManager:
    """Read and update an INI configuration file."""

    _TABLE = None

    def __init__(self, filename=None, path=None):
        """Load an INI or CONF file, optionally relative to path.

        If filename is omitted, use the class name with its first letter
        lowercased. Missing extensions default to .ini. A missing file is created, as in
        previous uWeb3 releases. Existing configuration files may be read-only.
        """
        if filename is None:
            name = type(self).__name__
            filename = name[0].lower() + name[1:]
        filename = os.fspath(filename)
        if not isinstance(filename, str) or not filename:
            raise ValueError("A configuration filename is required")
        if not filename.endswith((".ini", ".conf")):
            filename += ".ini"
        self.filename = filename
        self.file_location = os.path.abspath(os.path.join(path or "", filename))
        self.options = {}
        self.config = configparser.ConfigParser()
        self.mtime = None
        self._file_signature = None

        # Create an empty configuration without truncating an existing one.
        try:
            os.stat(self.file_location)
        except FileNotFoundError:
            try:
                fd = os.open(
                    self.file_location, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
            except FileExistsError:
                pass
            else:
                os.close(fd)
        self.Read()

    @classmethod
    def TableName(cls):
        """Settings are stored in files, not database tables."""
        raise NotImplementedError("SettingsManager does not have a table")

    @staticmethod
    def _FileSignature(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def _Publish(self, config, info=None):
        # PageMaker and ConnectionManager may retain references to this mapping.
        sections = config._sections
        if sections is not self.options:
            self.options.clear()
            self.options.update(sections)
            config._sections = self.options
        self.config = config
        self.mtime = info.st_mtime_ns if info is not None else None
        self._file_signature = self._FileSignature(info) if info is not None else None

    def Read(self):
        """Reload a changed file. Return True if loaded, False if unchanged."""
        info = os.stat(self.file_location)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Configuration must be a regular file")
        if self.mtime is not None and self._FileSignature(info) == self._file_signature:
            return False

        # Parse into a fresh object so deleted settings disappear, and a parse
        # failure leaves the last successfully loaded configuration intact.
        config = configparser.ConfigParser()
        with open(self.file_location, encoding="utf-8") as configfile:
            before = os.fstat(configfile.fileno())
            config.read_file(configfile)
            after = os.fstat(configfile.fileno())
        if self._FileSignature(before) != self._FileSignature(after):
            raise RuntimeError("Configuration changed while being read")

        self._Publish(config, after)
        return True

    def _EditableConfig(self):
        # Notice external changes before editing and avoid publishing an edit
        # until the write succeeds.
        self.Read()
        return copy.deepcopy(self.config)

    def Create(self, section, key, value):
        """Create a setting, refusing to overwrite an existing option."""
        config = self._EditableConfig()
        if not config.has_section(section) and section != config.default_section:
            config.add_section(section)
        if config.has_option(section, key):
            raise ValueError("key already exists")
        config.set(section, key, value)
        self._Write(config=config)

    def Update(self, section, key, value):
        """Create or update a setting."""
        config = self._EditableConfig()
        if not config.has_section(section) and section != config.default_section:
            config.add_section(section)
        config.set(section, key, value)
        self._Write(config=config)

    def Delete(self, section, key=None):
        """Delete an option, or an entire section if key is None."""
        config = self._EditableConfig()
        if key is None:
            config.remove_section(section)
        else:
            config.remove_option(section, key)
        self._Write(config=config)
        return True

    def _Write(self, reread=True, config=None):
        """Store settings atomically, retaining existing file permissions.

        Atomic replacement protects readers against partial writes. It is not
        a multi-process read/modify/write lock.
        """
        if config is None:
            config = self.config
        # Follow trusted, administrator-configured symlinks, rather than
        # replacing the link itself when publishing the new contents.
        target = os.path.realpath(self.file_location)
        info = os.stat(target)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Configuration must be a regular file")
        if not os.access(target, os.W_OK):
            raise PermissionError(
                "SettingsManager missing permissions to write file: %s"
                % self.file_location
            )
        fd, temporary = tempfile.mkstemp(
            prefix=".settings-", dir=os.path.dirname(target)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as configfile:
                config.write(configfile)
                configfile.flush()
                if hasattr(os, "fchown"):
                    current = os.fstat(configfile.fileno())
                    if (current.st_uid, current.st_gid) != (info.st_uid, info.st_gid):
                        os.fchown(configfile.fileno(), info.st_uid, info.st_gid)
                os.chmod(temporary, stat.S_IMODE(info.st_mode))
                os.fsync(configfile.fileno())

            if self._FileSignature(os.stat(self.file_location)) != self._file_signature:
                raise RuntimeError(
                    "Configuration changed before write; reload and retry"
                )
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

        self.mtime = None
        if reread:
            return self.Read()
        self._Publish(config)
        return True


class SecureCookie(TransactionMixin):
    """Stateless, signed JSON cookies with a CRUD-style interface.
    The contents are authenticated, not encrypted. A valid cookie indicates
    that an issuer with the application's signing secret issued the contents;
    it does not establish that the referenced database record still exists.

    Subclasses use their table name as the cookie name and signing purpose.
    Override COOKIE_ATTRIBUTES to specify browser scope and policy.
    """

    HASHTYPE = "sha256"
    _TABLE = None
    _CONNECTOR = "signedCookie"
    _VERSION = "v1"
    _MAX_TOKEN_LENGTH = 4095
    COOKIE_ATTRIBUTES = {
        "path": "/",
        "secure": True,
        "httponly": True,
        "samesite": "Lax",
    }

    def __init__(self, connection):
        """Wrap the request-local cookie mapping supplied by the connector."""
        self.connection = connection
        if hasattr(type(connection), "RelevantConnection"):
            connection = connection.RelevantConnection(level=1)
        self._cookie_connection = connection
        self.request, self.cookies, self.cookie_salt = connection
        self.debug = getattr(connection, "debug", False)

        if isinstance(self.cookie_salt, str):
            self._signing_key = self.cookie_salt.encode("utf-8")
        elif isinstance(self.cookie_salt, (bytes, bytearray)):
            self._signing_key = bytes(self.cookie_salt)
        else:
            raise TypeError("Cookie signing secret must be text or bytes")
        if not self._signing_key:
            raise ValueError("Cookie signing secret must not be empty")

        self._attrs = dict(SecureCookie.COOKIE_ATTRIBUTES)
        self._attrs.update(self.COOKIE_ATTRIBUTES)
        if sys.version_info < (3, 8):
            self._attrs.pop("samesite", None)
        for key in ("max_age", "max-age", "expires"):
            self._attrs.pop(key, None)

        self._cached_token = None
        self._rawcookie = ""
        self._valid = False
        self._expires = None

    def __str__(self):
        return str(self.rawcookie)

    @classmethod
    def TableName(cls):
        """Return the cookie name, derived from the class unless overridden."""
        if cls._TABLE:
            return cls._TABLE
        name = cls.__name__
        return name[0].lower() + name[1:]

    @property
    def valid(self):
        """Whether an authentic, unexpired cookie is present."""
        self._Refresh()
        return self._valid

    @property
    def rawcookie(self):
        """Return decoded JSON data, or the legacy empty string if invalid.

        Use valid to distinguish a missing cookie from a valid falsy JSON value.
        """
        self._Refresh()
        return self._rawcookie

    def Read(self):
        """Return the current decoded cookie data."""
        return self.rawcookie

    @classmethod
    def Create(cls, connection, data, **attrs):
        """Issue a new signed cookie and return a request-local model instance.

        As in older versions, creating an existing cookie replaces its value.
        Keyword attributes are passed to Request.AddCookie. max_age (seconds)
        or expires (HTTP date) also sets an authenticated server-side deadline.
        """
        cookie = cls(connection)
        attributes = {}
        expiry_keys = ("max_age", "max-age", "expires")
        # Explicit lifetime arguments override the subclass's lifetime defaults.
        if not any(key in attrs for key in expiry_keys):
            attributes.update(
                (key, cookie.COOKIE_ATTRIBUTES[key])
                for key in expiry_keys
                if key in cookie.COOKIE_ATTRIBUTES
            )
        attributes.update(attrs)
        cookie._Store(data, attributes)
        return cookie

    def Update(self, data, **attrs):
        """Replace a valid cookie, preserving its signed expiry unless overridden."""
        if not self.valid:
            raise ValueError(f"No valid cookie with name `{self.TableName()}` found")
        self._Store(data, attrs, previous_expiry=self._expires)
        return self

    def Delete(self, **attrs):
        """Expire the browser cookie and remove it from this request's mapping.

        For a cookie issued with a custom path or domain, supply the same scope
        here, or configure it consistently on the subclass.
        """
        name = self.TableName()
        attributes = dict(self._attrs)
        attributes.update(attrs)
        attributes.pop("max-age", None)
        attributes["max_age"] = 0
        attributes["expires"] = "Thu, 01 Jan 1970 00:00:00 GMT"
        # Request.DeleteCookie does not currently support path/domain attributes.
        if hasattr(self._cookie_connection, "delete"):
            self._cookie_connection.delete(name, **attributes)
        else:
            self.request.AddCookie(name, "", **attributes)
            self.cookies.pop(name, None)
        self._cached_token = None
        self._rawcookie = ""
        self._valid = False
        self._expires = None

    def _Refresh(self):
        """Validate a changed request cookie and recheck cached expiry."""
        token = self.cookies.get(self.TableName())
        if token != self._cached_token:
            self._cached_token = token
            self._valid, self._rawcookie, self._expires = self._Validate(token)
        if self._valid and self._expires is not None and time.time() >= self._expires:
            self._valid, self._rawcookie = False, ""

    @staticmethod
    def _Expiry(attributes, previous_expiry):
        """Normalize cookie age/date attributes and return the signed deadline."""
        missing = object()
        max_age = attributes.pop("max_age", missing)
        alternate = attributes.pop("max-age", missing)
        if max_age is not missing and alternate is not missing:
            raise ValueError("Specify max_age or max-age, not both")
        if max_age is missing:
            max_age = alternate
        expires = attributes.pop("expires", missing)

        if max_age is not missing and max_age is not None:
            if type(max_age) is int:
                seconds = max_age
            elif isinstance(max_age, str):
                seconds = int(max_age)
            else:
                raise ValueError("max_age must be an integer number of seconds")
            deadline = int(time.time()) + seconds
            attributes["max_age"] = seconds
        elif expires is not missing and expires is not None:
            if isinstance(expires, datetime.datetime):
                date = expires
            elif isinstance(expires, str):
                date = email.utils.parsedate_to_datetime(expires)
            else:
                raise ValueError("expires must be an HTTP date or datetime")
            if date.tzinfo is None:
                date = date.replace(tzinfo=datetime.UTC)
            deadline = int(date.timestamp())
        elif max_age is not missing or expires is not missing:
            deadline = None
        else:
            deadline = previous_expiry

        if deadline is not None:
            attributes["expires"] = email.utils.formatdate(deadline, usegmt=True)
        return deadline

    def _Store(self, data, attrs, previous_expiry=None):
        """Issue a cookie, updating local state only after the header succeeds."""
        attributes = dict(self._attrs)
        attributes.update(attrs)
        deadline = self._Expiry(attributes, previous_expiry)
        token = self._CreateToken(data, deadline)
        name = self.TableName()
        if hasattr(self._cookie_connection, "insert"):
            self._cookie_connection.insert(name, token, **attributes)
        else:
            self.request.AddCookie(name, token, **attributes)
            self.cookies[name] = token
        self._attrs = {
            key: value
            for key, value in attributes.items()
            if key not in ("max_age", "max-age", "expires")
        }
        # Decode the issued token instead of holding a reference to caller data.
        self._cached_token = None
        self._Refresh()

    def _Signature(self, signed):
        """Authenticate the format, cookie name and exact encoded payload."""
        name = self.TableName().encode("utf-8")
        message = b"uweb3.securecookie\x00" + name + b"\x00" + signed.encode("ascii")
        # v1 fixes the algorithm; never negotiate it using client-provided data.
        return hmac.new(self._signing_key, message, digestmod="sha256").hexdigest()

    def _CreateToken(self, data, expires):
        """Serialize a JSON envelope and sign its encoded representation."""
        payload = json.dumps(
            {"data": data, "exp": expires},
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        signed = self._VERSION + "." + self._encode(payload)
        token = signed + "." + self._Signature(signed)
        # Request.AddCookie applies its outgoing cookie length limit.
        return token

    def _Validate(self, token):
        """Authenticate a token before decoding its JSON payload."""
        invalid = (False, "", None)
        if (
            not isinstance(token, str)
            or not token
            or len(token) > self._MAX_TOKEN_LENGTH
        ):
            return invalid
        try:
            version, payload, signature = token.split(".")
            if version != self._VERSION or len(signature) != 64:
                return invalid
            signed = version + "." + payload
            if not hmac.compare_digest(signature, self._Signature(signed)):
                return invalid
            envelope = json.loads(self._decode(payload))
            if not isinstance(envelope, dict) or set(envelope) != {"data", "exp"}:
                return invalid
            expires = envelope["exp"]
            if expires is not None and (
                type(expires) is not int or time.time() >= expires
            ):
                return invalid
            return True, envelope["data"], expires
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return invalid

    @staticmethod
    def _encode(data):
        """Encode UTF-8 data as URL-safe Base64 without padding."""
        return (
            base64.urlsafe_b64encode(data.encode("utf-8")).decode("ascii").rstrip("=")
        )

    @staticmethod
    def _decode(data):
        """Decode URL-safe Base64 data."""
        padded = data + "=" * (-len(data) % 4)
        return base64.b64decode(padded, altchars=b"-_", validate=True).decode("utf-8")


# Record classes have many methods, this is not an actual problem.
# pylint: disable=R0904
class BaseRecord(TransactionMixin, dict):
    """Basic database record wrapping class.

    This allows structured database manipulation for applications. Supported
    features include:
    * Loading a record from Primary Key;
    * Deleting a record by Primary Key;
    * Deleting an existing open record;
    * Listing all records of the current type;
    * Calculating the minimum changed set and storing this to the database.
    """

    _LOAD_METHOD = "FromPrimary"
    _PRIMARY_KEY = "ID"
    _TABLE = None

    def __init__(self, connection, record, run_init_hook=True):
        """Initializes a BaseRecord instance.

        Arguments:
          @ connection: object
            The database connection to use for further queries.
          @ record: mapping
            A field:value mapping of the database record information.
          % run_init_hook: bool ~~ True
            States whether or not the `_PostInit()` hook should be run after
            the other initialization steps have completed.
        """
        super().__init__(record)
        if not hasattr(BaseRecord, "_SUBTYPES"):
            # Adding classes at runtime is pretty rare, but fails this code.
            BaseRecord._SUBTYPES = dict(RecordTableNames())
        self.connection = connection
        self._record = copy.deepcopy(self._DataRecord())
        # _PostInit hook should run after making a live copy of the data, so that
        # mirrored data transforms between _PostInit and _PreSave will not trigger
        # the record to be updated on saves where the data hasn't actually changed.
        if run_init_hook:
            self._PostInit()

    def __eq__(self, other):
        """Simple equality comparison for database objects.

        To compare equal, two objects must:
          1) Be of the same type;
          2) Have the same primary key which is NOT None;
          3) Have the same content.

        In the case that the compared objects have foreign relations, these  will be
        compared as well (recursively). If only one of the objects has foreign
        relations loaded, only the primary key value will be compared to the value
        in the other Record.
        """
        return self._Equals(other, set())

    def _Equals(self, other, seen):
        if self is other:
            return True
        if type(self) is not type(other):
            return False
        try:
            key = self.key
            other_key = other.key
        except KeyError:
            return False
        if key is None or key != other_key:
            return False
        if dict.keys(self) != dict.keys(other):
            return False
        pair = (id(self), id(other))
        if pair in seen:
            return True
        seen.add(pair)
        # Compare already-loaded values without issuing new foreign queries.
        for field, value in dict.items(self):
            other_value = dict.__getitem__(other, field)
            if isinstance(value, BaseRecord) and isinstance(other_value, BaseRecord):
                if not value._Equals(other_value, seen):
                    return False
            elif isinstance(value, BaseRecord) or isinstance(other_value, BaseRecord):
                if self._ValueOrPrimary(value) != self._ValueOrPrimary(other_value):
                    return False
            elif value != other_value:
                return False
        return True

    def __hash__(self):
        """Returns the hashed value of the key."""
        return hash(self.key)

    def __int__(self):
        """Returns the integer key value of the Record.

        For record objects where the primary key value is not (always) an integer,
        this function will raise an error in the situations where it is not.
        """
        key_val = self._ValueOrPrimary(self.key)
        if not isinstance(key_val, (int)):
            # We should not truncate floating point numbers.
            # Nor turn strings of numbers into an integer.
            raise ValueError("The primary key is not an integral number.")
        return key_val

    def __ne__(self, other):
        """Returns the proper inverse of __eq__."""
        # Without this, the non-equal checks used in __eq__ will not work,
        # and the  `!=` operator would not be the logical inverse of `==`.
        return not self == other

    def __repr__(self):
        return f"{type(self).__name__}({super().__repr__()})"

    def __str__(self):
        return "{}({{{}}})".format(
            self.__class__.__name__,
            ", ".join("%r: %r" % item for item in self.items()),
        )

    def copy(self):
        """Returns a shallow copy of the Record that is a new functional Record."""
        return self.__class__(self.connection, super().copy(), run_init_hook=False)

    # ############################################################################
    # Rich comparators
    #
    def __gt__(self, other):
        """Index of this record is greater than the other record's.

        This requires both records to be of the same record class."""
        if type(self) is type(other):
            return self.key > other.key
        return NotImplemented

    def __ge__(self, other):
        """Index of this record is greater than, or equal to, the other record's.

        This requires both records to be of the same record class."""
        if type(self) is type(other):
            return self.key >= other.key
        return NotImplemented

    def __lt__(self, other):
        """Index of this record is smaller than the other record's.

        This requires both records to be of the same record class."""
        if type(self) is type(other):
            return self.key < other.key
        return NotImplemented

    def __le__(self, other):
        """Index of this record is smaller than, or equal to, the other record's.

        This requires both records to be of the same record class."""
        if type(self) is type(other):
            return self.key <= other.key
        return NotImplemented

    # ############################################################################
    # Hooks for things to run before and after creating and updating records
    #
    def _PreCreate(self, _cursor):
        """Hook that runs before creating (inserting) a Record in the database.

        Typically you would verify values of the Record in this step, or transform
        the data for database-safe insertion. If the data is transformed here, this
        transformation should be reversed in `_PostCreate()`.

        Returning False from this method will halt the creation of the record.
        """
        return True

    def _PreSave(self, _cursor):
        """Hook that runs before saving (updating) a Record in the database.

        Typically you would verify values of the Record in this step, or transform
        the data for database-safe insertion. If the data is transformed here, this
        transformation should be reversed in `_PostSave()`.

        Returning False from this method will halt the updating of the record.
        """
        return True

    def _PostInit(self):
        """Hook that runs after initializing a Record instance.

        This typically runs on every instance, but can be suppressed. Records that
        are newly created using the `Create()` classmethod will NOT have this hook
        run. They should use `_PreCreate()` and `_PostCreate()` methods.

        Any transforms done after creating and saving should likely be present here.
        """

    def _PostCreate(self, _cursor):
        """Hook that runs after creating (inserting) a Record in the database.

        Any transforms that were performed on the data should be reversed here.
        """

    def _PostSave(self, _cursor):
        """Hook that runs after saving (updating) a Record in the database.

        Any transforms that were performed on the data should be reversed here.
        """

    def _PreDelete(self):
        """Hook that runs before deleting a Record in the database.
        Returning False from this method will halt the deletion of the record.
        """
        return True

    def _PostDelete(self):
        """Hook that runs after deleting a Record in the database."""

    # ############################################################################
    # Base record functionality methods, to be implemented by subclasses.
    # Some methods have a generic implementation, but may need customization,
    #
    @classmethod
    def Create(cls, connection, record):
        """Creates a proper record object and stores it to the database.

        After storing it to the database, the live object is returned

        Arguments:
          @ connection: object
            Database connection to use for the created record..
          @ record: mapping
            The record data to write to the database.

        Returns:
          BaseRecord: the record that was created from the initiation mapping.
        """
        raise NotImplementedError

    @classmethod
    def DeletePrimary(cls, connection, key):
        """Deletes a database record based on the primary key value.

        Arguments:
          @ connection: object
            Database connection to use.
          @ pkey_value: obj
            The value for the primary key field
        """
        raise NotImplementedError

    def Delete(self):
        """Deletes a loaded record based on `self.TableName` and `self.key`.

        For deleting an unloaded object, use the classmethod `DeletePrimary`.
        """
        if self._PreDelete() is False:
            return False
        self.DeletePrimary(self.connection, self.key)
        self._record.clear()
        self.clear()
        self._PostDelete()

    @classmethod
    def FromPrimary(cls, connection, pkey_value):
        """Returns the Record object that belongs to the given primary key value.

        Arguments:
          @ connection: object
            Database connection to use.
          @ pkey_value: obj
            The value for the primary key field

        Raises:
          NotExistError:
            There is no record that matches the given primary key value.

        Returns:
          Record: Database record abstraction class.
        """
        raise NotImplementedError

    @classmethod
    def List(cls, connection, conditions=None):
        """Yields a Record object for every table entry.

        Arguments:
          @ connection: object
            Database connection to use.
          % conditions: str / iterable ~~ None
            Optional query portion that will be used to limit the list of results

        Yields:
          Record: Database record abstraction class.
        """
        raise NotImplementedError

    def Save(self):
        """Saves the changes made to the record.

        This performs an update to the record, except when `create_new` if set to
        True, in which case the record is inserted.

        Arguments:
          % create_new: bool ~~ False
            Tells the method to create a new record instead of updating a current.
            This should be used when Save is called by the Create() method.
        """
        raise NotImplementedError

    @classmethod
    def _LoadAsForeign(cls, connection, relation_value, method=None):
        """Loads a record as a foreign relation of another.

        Defaults to using the _LOAD_METHOD defined on the class, but when
        provided the optional `method` argument, this named method is used instead.
        """
        if method is None:
            method = cls._LOAD_METHOD
        return getattr(cls, method)(connection, relation_value)

    # ############################################################################
    # Functions for tracking table and primary key values
    #
    def _Changes(self):
        """Returns the differences of the current state vs the last stored state."""
        sql_record = self._DataRecord()
        return {
            key: value
            for key, value in sql_record.items()
            if key not in self._record or self._record[key] != value
        }

    def _DataRecord(self):
        """Returns a dictionary of the record's database values
        For any Record object present, its primary key value (`Record.key`) is used.
        """
        return {key: self._ValueOrPrimary(value) for key, value in super().items()}

    @staticmethod
    def _ValueOrPrimary(value):
        """Returns the value, or its primary key value if it's a Record."""
        seen = set()
        while isinstance(value, BaseRecord):
            if id(value) in seen:
                raise Error("Circular record key reference")
            seen.add(id(value))
            if isinstance(value, VersionedRecord):
                value = dict.get(value, value.RecordKey())
            elif getattr(value, "_RECORD_KEY", None):
                value = dict.get(value, value._RECORD_KEY)
            else:
                value = value.key
        return value

    @classmethod
    def TableName(cls):
        """Returns the database table name for the Record class.

        If this is not explicitly defined by the class constant `_TABLE`, the return
        value will be the class name with the first letter lowercased.
        """
        if cls._TABLE:
            return cls._TABLE
        name = cls.__name__
        return name[0].lower() + name[1:]

    # Pylint falsely believes this property is overwritten by its setter later on.
    # pylint: disable=E0202
    @property
    def key(self):
        """Returns the primary key for the object.

        This is used for the Save/Update methods, where foreign relations should be
        stored by their primary key.
        """
        if isinstance(self._PRIMARY_KEY, tuple):
            return tuple(
                self._ValueOrPrimary(dict.__getitem__(self, key))
                for key in self._PRIMARY_KEY
            )
        return dict.get(self, self._PRIMARY_KEY)

    # pylint: enable=E0202

    # Pylint doesn't understand property setters at all.
    # pylint: disable=E0102, E0202, E1101
    @key.setter
    def key(self, value):
        """Sets the value of the primary key."""
        if isinstance(self._PRIMARY_KEY, tuple):
            if not isinstance(value, tuple) or len(value) != len(self._PRIMARY_KEY):
                raise ValueError("Incorrect number of values for compound key.")
            for key, key_val in zip(self._PRIMARY_KEY, value):
                self[key] = key_val
        else:
            self[self._PRIMARY_KEY] = value

    # pylint: enable=E0102, E0202, E1101

    Error = Error
    AlreadyExistError = AlreadyExistError
    NotExistError = NotExistError
    PermissionError = PermissionError


class Record(BaseRecord):
    """Extensions to the Record abstraction for relational database use."""

    _FOREIGN_RELATIONS = {}
    _CONNECTOR = "mysql"
    SEARCHABLE_COLUMNS = []

    # ############################################################################
    # Methods enabling auto-loading
    #
    def GetRaw(self, field):
        """Returns the value of the field, suppressing auto-loading."""
        return super().__getitem__(field)

    def __getitem__(self, field):
        """Returns the value corresponding to a given `field`.

        If a field represents a foreign relation, this will be delegated to
        the `_LoadForeign` method.
        """
        value = super().__getitem__(field)
        return self._LoadForeign(field, value)

    def _LoadForeign(self, field, value):
        """Loads and returns objects referenced by foreign key.

        This is done by checking the `field` against the class' `_FOREIGN_RELATIONS`
        mapping. If a match is found, `_LoadForeignFromRelationsTable` is executed
        and its return value returned.

        If the `field` is not present in the class mapping, it will be checked
        against table names for each of the subclasses of Record. This mapping is
        maintained in `_SUBTYPES`. If a match is found, an instance of the
        corresponding class will replace the existing value, and will subsequently
        be returned.

        If the `field` is not present in either mapping, its value will remain
        unchanged, and returned as such.

        N.B. If the field name the same as the record's `TableName`, it will NOT be
        automatically resolved. The assumption is that the field will not contain a
        meaningful reference. This behavior can be altered by specifying the
        relation in the _FOREIGN_RELATIONS class constant.

        Arguments:
          @ field: str
            The field name to be checked for foreign references
          @ value: obj
            The current value for the field. This is used as lookup index in case
            of foreign references.

        Returns:
          obj: The value belonging to the given `field`. In case of resolved foreign
               references, this will be the referenced object. Else it's unchanged.
        """
        if value is None:
            return None
        elif not isinstance(value, BaseRecord):
            if field in self._FOREIGN_RELATIONS:
                value = self._LoadUsingForeignRelations(
                    self._FOREIGN_RELATIONS[field], field, value
                )
            elif field == self.TableName():
                return value
            elif field in self._SUBTYPES:
                value = self._SUBTYPES[field]._LoadAsForeign(self.connection, value)
            self[field] = value
        return value

    def _LoadUsingForeignRelations(self, foreign_cls, field, value):
        """Loads and returns foreign relation based on given class (name).

        The action taken depends on the given `cls`. If the given class is None (or
        otherwise boolean false), no action will be taken, and the value will be
        returned unchanged.

        If the class is given as string, it will be loaded from the current module.
        It should be a proper subclass of Record, after which the current `value` is
        used to create a record using `cls._LoadAsForeign`.

        Arguments:
          @ foreign_cls: Record / str / dict
            The class name or actual type to create an instance from. Could also
            be a dictionary with `class` and `loader` keys that indicate class and
            method to use for loading foreign relations.
          @ field: str
            The field name to be checked for foreign references
          @ value: obj
            The current value for the field. This is used as lookup index in case
            of foreign references.

        Raises:
          ValueError: If the class name cannot be found, or the type is not a
                      subclass of Record.

        Returns:
          obj: The value belonging to the given `field`. In case of resolved foreign
               references, this will be the referenced object. Else it's unchanged.
        """

        def GetRecordClass(cls):
            """Returns the record class or loads it from its string name"""
            if isinstance(cls, str):
                try:
                    cls = getattr(sys.modules[self.__module__], cls)
                except AttributeError:
                    raise ValueError(
                        "Bad _FOREIGN_RELATIONS map: Target %r not a class in %r"
                        % (cls, self.__module__)
                    )
            if not issubclass(cls, Record):
                raise ValueError(
                    "Bad _FOREIGN_RELATIONS map: "
                    "Target %r not a subclass of Record" % cls.__name__
                )
            return cls

        if foreign_cls is None:
            return value
        if type(foreign_cls) is dict:
            cls = GetRecordClass(foreign_cls["class"])
            loader = foreign_cls.get("loader")
            return cls._LoadAsForeign(self.connection, value, method=loader)
        return GetRecordClass(foreign_cls)._LoadAsForeign(self.connection, value)

    # ############################################################################
    # Override basic dict methods so that autoload mechanisms function on them.
    #
    def get(self, key, default=None):
        """Returns the value for `key` if its present, otherwise `default`."""
        if key not in self:
            return default
        return self[key]

    def pop(self, field, *default):
        """Pops the value corresponding to the field from the Record.

        If the field does not exist, either KeyError or an optional default value
        is returned instead.
        """
        try:
            value = self[field]
        except KeyError:
            if not default:
                raise
            return default[0]
        del self[field]
        return value

    def iteritems(self):
        """Yields all field+value pairs in the Record.

        N.B. This automatically resolves foreign references.
        """
        return ((key, self[key]) for key in self)

    def itervalues(self):
        """Yields all values in the Record, loading foreign references."""
        return (self[key] for key in self)

    def items(self):
        """Returns a list of field+value pairs in the Record.

        N.B. This automatically resolves foreign references.
        """
        return list(self.iteritems())

    def values(self):
        """Returns a list of values in the Record, loading foreign references."""
        return list(self.itervalues())

    # ############################################################################
    # Private methods to be used for development
    #
    @classmethod
    def _FromParent(
        cls,
        parent,
        relation_field=None,
        conditions=None,
        limit=None,
        offset=None,
        order=None,
        yield_unlimited_total_first=False,
    ):
        """Returns all `cls` objects that are a child of the given parent.

        This utilized the parent's _Children method, with either this class'
        TableName or the filled out `relation_field`.

        Arguments:
          @ parent: Record
            The parent for who children should be found in this class
          % relation_field: str ~~ cls.TableName()
            The fieldname in this class' table which relates to the parent's primary
            key. If not given, parent.TableName() will be used.
          % conditions: str / iterable ~~ None
            The extra condition(s) that should be applied when querying for records.
          % limit: int ~~ None
            Specifies a maximum number of items to be yielded. The limit happens on
            the database side, limiting the query results.
          % offset: int ~~ None
            Specifies the offset at which the yielded items should start. Combined
            with limit this enables proper pagination.
          % order: iterable of str/2-tuple
            Defines the fields on which the output should be ordered. This should be
            a list of strings or 2-tuples. The string or first item indicates the
            field, the second argument defines descending order
            (desc. if True).
          % yield_unlimited_total_first: bool ~~ False
            Instead of yielding only Record objects, the first item returned is the
            number of results from the query if it had been executed without limit.
        """
        if not isinstance(parent, Record):
            raise TypeError("parent argument should be a Record type.")
        relation_field = relation_field or parent.TableName()
        relation_value = parent.connection.EscapeLiteral(cls._ValueOrPrimary(parent))
        qry_conditions = [
            "%s = %s"
            % (parent.connection.EscapeIdentifier(relation_field), relation_value)
        ]
        if conditions:
            if isinstance(conditions, str):
                qry_conditions.append(conditions)
            else:
                qry_conditions.extend(conditions)

        firstrow = yield_unlimited_total_first  # set a flag to skip the linking of
        # the first row to our parent, as that will be the full record cound instead
        # of a record
        for record in cls.List(
            parent.connection,
            conditions=qry_conditions,
            limit=limit,
            offset=offset,
            order=order,
            yield_unlimited_total_first=yield_unlimited_total_first,
        ):
            if not firstrow:
                record[relation_field] = parent.copy()
            firstrow = False
            yield record

    def _Children(
        self,
        child_class,
        relation_field=None,
        conditions=None,
        limit=None,
        offset=None,
        order=None,
        yield_unlimited_total_first=False,
    ):
        """Returns all `child_class` objects related to this record.

        The table for the given `child_class` will be queried for all fields where
        the `relation_field` is the same as this record's primary key (`self.key`).

        These records will then be yielded as instances of the child class.

        Arguments:
          @ child_class: type (Record subclass)
            The child class whose objects should be found.
          % relation_field: str ~~ self.TableName()
            The fieldname in the `child_class` table which relates that table to the
            table for this record.
          % conditions: str / iterable ~~
            The extra condition(s) that should be applied when querying for records.
          % limit: int ~~ None
            Specifies a maximum number of items to be yielded. The limit happens on
            the database side, limiting the query results.
          % offset: int ~~ None
            Specifies the offset at which the yielded items should start. Combined
            with limit this enables proper pagination.
          % order: iterable of str/2-tuple
            Defines the fields on which the output should be ordered. This should be
            a list of strings or 2-tuples. The string or first item indicates the
            field, the second argument defines descending order (desc. if True).
          % yield_unlimited_total_first: bool ~~ False
            Instead of yielding only Record objects, the first item returned is the
            number of results from the query if it had been executed without limit.
        """
        # Delegating to let child class handle its own querying. These are methods
        # for development, and are private only to prevent name collisions.
        # pylint: disable=W0212
        return child_class._FromParent(
            self,
            relation_field=relation_field,
            conditions=conditions,
            limit=limit,
            offset=offset,
            order=order,
            yield_unlimited_total_first=yield_unlimited_total_first,
        )

    def _DeleteChildren(self, child_class, relation_field=None):
        """Deletes all `child_class` objects related to this record.

        The table for the given `child_class` will be queried for all fields where
        the `relation_field` is the same as this record's primary key (`self.key`).

        Arguments:
          @ child_class: type (Record subclass)
            The child class whose objects should be deleted.
          % relation_field: str ~~ self.TableName()
            The fieldname in the `child_class` table which relates that table to the
            table for this record.
        """
        relation_field = relation_field or self.TableName()
        with self.connection as cursor:
            safe_key = self.connection.EscapeLiteral(self.key)
            cursor.Delete(
                table=child_class.TableName(),
                conditions="%s=%s"
                % (self.connection.EscapeIdentifier(relation_field), safe_key),
            )

    @classmethod
    def _PrimaryKeyCondition(cls, connection, value):
        """Returns the primary key condition to be used."""
        if isinstance(cls._PRIMARY_KEY, tuple):
            if not isinstance(value, tuple):
                raise TypeError(
                    "Compound keys should be loaded using a tuple of key values."
                )
            if len(value) != len(cls._PRIMARY_KEY):
                raise ValueError("Not enough values (%d) for compound key.", len(value))
            values = tuple(map(cls._ValueOrPrimary, value))
            return " AND ".join(
                f"{connection.EscapeIdentifier(field)} = {literal}"
                for field, literal in zip(
                    cls._PRIMARY_KEY, connection.EscapeSequence(values)
                )
            )
        return "{}.{} = {}".format(
            connection.EscapeField(cls.TableName()),
            connection.EscapeIdentifier(cls._PRIMARY_KEY),
            connection.EscapeLiteral(cls._ValueOrPrimary(value)),
        )

    def _RecordCreate(self, cursor):
        """Inserts the record's current values in the database as a new record.

        Upon success, the record's primary key is set to the result's insertid
        """
        try:
            values = self._DataRecord()
            # Compound key case
            if isinstance(self._PRIMARY_KEY, tuple):
                auto_inc_field = set(self._PRIMARY_KEY) - set(values)
                if auto_inc_field:
                    raise ValueError(
                        "No value for compound key field(s): %s"
                        % (", ".join(map(repr, auto_inc_field)))
                    )
                result = cursor.Insert(table=self.TableName(), values=values)
                self._record = copy.deepcopy(self._DataRecord())
                return result
            # Single-column key case
            result = cursor.Insert(table=self.TableName(), values=values)
            if result.insertid:
                self.key = result.insertid
            self._record = copy.deepcopy(self._DataRecord())
        except cursor.OperationalError as err_obj:
            if _IsBadFieldError(err_obj):
                raise BadFieldError(
                    err_obj.args[1] if len(err_obj.args) > 1 else str(err_obj)
                ) from err_obj
            raise DatabaseError(err_obj) from err_obj

    def _RecordUpdate(self, cursor):
        """Updates the existing database entry with the record's current values.

        The constraint with which the record is updated is the name and value of the
        Record's primary key (`self._PRIMARY_KEY` and `self.key` resp.)
        """
        try:
            if isinstance(self._PRIMARY_KEY, tuple):
                primary = tuple(self._record[key] for key in self._PRIMARY_KEY)
            else:
                primary = self._record[self._PRIMARY_KEY]
        except KeyError:
            raise Error(
                "Cannot update record without pre-existing primary key."
            ) from None
        try:
            cursor.Update(
                table=self.TableName(),
                values=self._Changes(),
                conditions=self._PrimaryKeyCondition(self.connection, primary),
            )
        except cursor.OperationalError as err_obj:
            if _IsBadFieldError(err_obj):
                raise BadFieldError(
                    err_obj.args[1] if len(err_obj.args) > 1 else str(err_obj)
                ) from err_obj
            raise DatabaseError(err_obj) from err_obj

    def _SaveForeign(self, cursor):
        """Recursively saves all nested Record instances."""
        for value in super().items():
            if isinstance(value, Record):
                # Accessing protected members of a foreign class. Also, the only means
                # of recursively saving the record tree without opening multiple
                # database transactions (which would lead to exceptions really fast).
                # pylint: disable=W0212
                value._SaveForeign(cursor)
                value._SaveSelf(cursor)

    def _SaveSelf(self, cursor):
        """Updates the existing database entry with the record's current values.

        The constraint with which the record is updated is the name and value of the
        Record's primary key (`self._PRIMARY_KEY` and `self.key` resp.)
        """
        if self._PreSave(cursor) is False:
            return False
        difference = self._Changes()
        if difference:
            self._RecordUpdate(cursor)
            # Versioned inserts may have assigned a different physical key.
            current = self._DataRecord()
            self._record.update(
                copy.deepcopy(
                    {key: current[key] for key in difference if key in current}
                )
            )
        self._PostSave(cursor)
        return True

    # ############################################################################
    # Public methods for creation, deletion and storing Record objects.
    #
    @classmethod
    def Create(cls, connection, record):
        record = cls(connection, record, run_init_hook=False)
        with connection as cursor:
            # Accessing protected members of a foreign class.
            # pylint: disable=W0212
            if record._PreCreate(cursor) is False:
                return False
            record._RecordCreate(cursor)
            record._PostCreate(cursor)
        return record

    @classmethod
    def DeletePrimary(cls, connection, pkey_value):
        with connection as cursor:
            cursor.Delete(
                table=cls.TableName(),
                conditions=cls._PrimaryKeyCondition(connection, pkey_value),
            )

    @classmethod
    def FromPrimary(cls, connection, pkey_value):
        with connection as cursor:
            record = cursor.Select(
                table=cls.TableName(),
                conditions=cls._PrimaryKeyCondition(connection, pkey_value),
            )
        if not record:
            raise NotExistError(
                f"There is no {cls.__name__!r} for primary key {pkey_value!r}"
            )
        return cls(connection, record[0])

    @classmethod
    def List(
        cls,
        connection,
        conditions=None,
        limit=None,
        offset=None,
        order=None,
        yield_unlimited_total_first=False,
        search=None,
        tables=None,
        escape=True,
        fields=None,
        distinct=False,
    ):
        """Yields a Record object for every table entry.

        Arguments:
          @ connection: object
            Database connection to use.
          % conditions: str / iterable ~~ None
            Optional query portion that will be used to limit the list of results.
            If multiple conditions are provided, they are joined on an 'AND' string.
          % limit: int ~~ None
            Specifies a maximum number of items to be yielded. The limit happens on
            the database side, limiting the query results.
          % offset: int ~~ None
            Specifies the offset at which the yielded items should start. Combined
            with limit this enables proper pagination.
          % order: iterable of str/2-tuple
            Defines the fields on which the output should be ordered. This should be
            a list of strings or 2-tuples. The string or first item indicates the
            field, the second argument defines descending order (desc. if True).
          % yield_unlimited_total_first: bool ~~ False
            Instead of yielding only Record objects, the first item returned is the
            number of results from the query if it had been executed without limit.
          % search: str
            Specifies what string should be searched for in the default searchable
            database columns.
          % tables: str / iterable ~~ None
            Specifies what tables should be searched queried
          % escape: bool ~~ True
            Are conditions escaped?
          % fields: str / iterable ~~ *
            Specifies what fields should be returned
          % distinct: bool (optional).
            Performs a DISTINCT query if set to True.

        Yields:
          Record: Database record abstraction class.
        """
        if not tables:
            tables = [cls.TableName()]
        group = None
        if fields is None:
            fields = "%s.*" % cls.TableName()
        if search:
            group = "{}.{}".format(
                cls.TableName(),
                (
                    cls.RecordKey()
                    if getattr(cls, "RecordKey", None)
                    else cls._PRIMARY_KEY
                ),
            )
            tables, searchconditions = cls._GetSearchQuery(connection, tables, search)
            if isinstance(conditions, str):
                conditions = [conditions]
            else:
                conditions = list(conditions or ())
            conditions.extend(searchconditions)
        cacheable = False
        if not offset or offset < 0:
            offset = 0
        if hasattr(cls, "_addToCache"):
            # TODO dont cache partial / multi-table objects
            cacheable = True
            connection.modelcache["_stats"]["queries"].append(
                "%s Record.List" % cls.TableName()
            )
        with connection as cursor:
            records = cursor.Select(
                fields=fields,
                table=tables,
                conditions=conditions,
                limit=limit,
                offset=offset,
                order=order,
                totalcount=yield_unlimited_total_first,
                escape=escape,
                group=group,
                distinct=distinct,
            )
        if yield_unlimited_total_first:
            yield records.affected
        records = [cls(connection, record) for record in list(records)]

        yield from records

        if cacheable:
            list(cls._cacheListPreseed(records))

    # SQL Records have foreign relations, saving needs an extra argument for this.
    # pylint: disable=W0221
    def Save(self, save_foreign=False):
        """Saves the changes made to the record.

        This expands on the base Save method, providing a save_foreign that will
        recursively update all nested records when set to True.

        Arguments:
          % save_foreign: bool ~~ False
            If set, each Record (subclass) contained by this one will be saved as
            well. This recursive saving triggers *before* this record itself will be
            saved. N.B. each record is saved using a separate transaction, meaning
            that a failure to save this object will *not* roll back child saves.
        """
        with self.connection as cursor:
            if save_foreign:
                self._SaveForeign(cursor)
            if self._SaveSelf(cursor) is False:
                return False
        return self

    # pylint: enable=W0221

    @classmethod
    def _GetSearchQuery(cls, connection, tables, search):
        """Extract table information from the searchable columns list."""
        conditions = []
        # The generic model search is literal text, not a user-supplied SQL pattern.
        like = "like %s ESCAPE '!'" % connection.EscapeLikePattern(
            search.strip(), prefix=True, suffix=True
        )
        searchconditions = []
        thistable = cls.TableName()
        tables = [tables] if isinstance(tables, str) else list(tables)
        if not hasattr(BaseRecord, "_SUBTYPES"):
            BaseRecord._SUBTYPES = dict(RecordTableNames())
        for column in cls.SEARCHABLE_COLUMNS:
            if "." not in column:
                searchconditions.append(
                    "%s.%s %s"
                    % (
                        connection.EscapeField(thistable),
                        connection.EscapeIdentifier(column),
                        like,
                    )
                )
                continue
            field, column = column.split(".", 1)
            relation = cls._FOREIGN_RELATIONS.get(field)
            lookup_key = (
                relation.get("LookupKey") if isinstance(relation, dict) else None
            )
            other_cls = (
                relation.get("class") if isinstance(relation, dict) else relation
            )
            if other_cls is None:
                other_cls = cls._SUBTYPES.get(field)
            if isinstance(other_cls, str):
                other_cls = getattr(sys.modules[cls.__module__], other_cls)
            if not isinstance(other_cls, type) or not issubclass(other_cls, Record):
                raise ValueError("Invalid searchable relation: %s" % field)
            if other_cls._CONNECTOR != cls._CONNECTOR:
                raise ValueError("Search joins must use the same connector")
            othertable = other_cls.TableName()
            if othertable != thistable and othertable not in tables:
                key = lookup_key or (
                    other_cls.RecordKey()
                    if issubclass(other_cls, VersionedRecord)
                    else other_cls._PRIMARY_KEY
                )
                if isinstance(key, tuple):
                    raise ValueError("Search joins require a single-column lookup key")
                conditions.append(
                    "%s.%s = %s.%s"
                    % (
                        connection.EscapeField(thistable),
                        connection.EscapeIdentifier(field),
                        connection.EscapeField(othertable),
                        connection.EscapeIdentifier(key),
                    )
                )
                tables.append(othertable)
            searchconditions.append(
                "%s.%s %s"
                % (
                    connection.EscapeField(othertable),
                    connection.EscapeIdentifier(column),
                    like,
                )
            )
        if not searchconditions:
            raise ValueError("No searchable columns configured for %s" % thistable)
        conditions.append("(%s)" % " or ".join(searchconditions))
        return tables, conditions

    def __json__(self, complete=True, recursive=True):
        """Returns a dictionary representation of the Record.

        Arguments:
          % complete: bool ~~ False
            Whether the foreign references on the object should all be resolved before
            converting the Record to a dictionary. Either way, existing resolved
            references will be represented as complete dictionaries.

          Returns:
            dict: dictionary representation of the record.
        """
        record_dict = {}
        record = self if complete else dict(self)
        for key, value in record.items():
            if isinstance(value, BaseRecord):
                if complete and recursive and hasattr(value, "__json__"):
                    record_dict[key] = value.__json__(complete=True, recursive=True)
                else:
                    record_dict[key] = dict(value)
            else:
                record_dict[key] = value
        return record_dict


class VersionedRecord(Record):
    """Basic class for database table/record abstraction."""

    _LOAD_METHOD = "FromIdentifier"
    _RECORD_KEY = None

    # ############################################################################
    # RecordKey method, analogous to TableName
    #
    @classmethod
    def RecordKey(cls):
        """Returns the record identifier fieldname.

        If this is not explicitly defined by the class constant `_RECORD_KEY`, the
        return value will be the class' TableName() with 'ID' appended.
        """
        if cls._RECORD_KEY is not None:
            return cls._RECORD_KEY
        return cls.TableName() + "ID"

    # ############################################################################
    # Public methods for creation, deletion and storing Record objects.
    #
    @classmethod
    def FromIdentifier(cls, connection, identifier):
        """Returns the newest Record object that matches the given identifier.

        N.B. Newest is defined as 'last in lexicographical sort'.

        Arguments:
          @ connection: sqltalk.connection
            Database connection to use.
          @ identifier: obj
            The value of the record key field

        Raises:
          NotExistError:
            There is no Record that matches the given identifier.

        Returns:
          Record: The newest record for the given identifier.
        """
        safe_id = connection.EscapeLiteral(identifier)

        with connection as cursor:
            record = cursor.Select(
                table=cls.TableName(),
                order=[(cls._PRIMARY_KEY, True)],
                conditions="%s=%s"
                % (connection.EscapeIdentifier(cls.RecordKey()), safe_id),
                limit=1,
            )
        if not record:
            raise NotExistError(
                f"There is no {cls.__name__!r} for identifier {identifier!r}"
            )
        return cls(connection, record[0])

    @classmethod
    def List(
        cls,
        connection,
        conditions=None,
        limit=None,
        offset=None,
        order=None,
        yield_unlimited_total_first=False,
        search=None,
        tables=None,
        escape=True,
        fields=None,
    ):
        """Yields the latest Record for each versioned entry in the table.

        Arguments:
          @ connection: object
            Database connection to use.
          % conditions: str / iterable ~~ None
            Optional query portion that will be used to limit the list of results.
            If multiple conditions are provided, they are joined on an 'AND' string.
          % limit: int ~~ None
            Specifies a maximum number of items to be yielded. The limit happens on
            the database side, limiting the query results.
          % offset: int ~~ None
            Specifies the offset at which the yielded items should start. Combined
            with limit this enables proper pagination.
          % order: iterable of str/2-tuple
            Defines the fields on which the output should be ordered. This should
            be a list of strings or 2-tuples. The string or first item indicates the
            field, the second argument defines descending order (desc. if True).
          % yield_unlimited_total_first: bool ~~ False
            Instead of yielding only Record objects, the first item returned is the
            number of results from the query if it had been executed without limit.
          % search: str
            Specifies what string should be searched for in the default searchable
            database columns.
          % tables: str / iterable ~~ None
            Specifies what tables should be searched queried
          % escape: bool ~~ True
            Are conditions escaped?
          % fields: str / iterable ~~ *
            Specifies what fields should be returned

        Yields:
          Record: The Record with the newest version for each versioned entry.
        """
        if not tables:
            tables = [cls.TableName()]
        if not fields:
            fields = "%s.*" % cls.TableName()
        if search:
            search = search.strip()
            tables, searchconditions = cls._GetSearchQuery(connection, tables, search)
            if isinstance(conditions, str):
                conditions = [conditions]
            else:
                conditions = list(conditions or ())
            conditions.extend(searchconditions)
        cacheable = False
        if hasattr(cls, "_addToCache"):
            # TODO dont cache partial / multi-table objects
            cacheable = True
            connection.modelcache["_stats"]["queries"].append(
                "%s VersionedRecord.List" % cls.TableName()
            )
        with connection as cursor:
            field_escape = connection.EscapeField if escape else cursor.NoEscapeField
            query = """SELECT {fields}
          FROM {tables},
               (SELECT MAX({primary}) AS `max`
                FROM {table}
                GROUP BY {record_key}) AS `versions`
          WHERE {table}.{primary} = `versions`.`max`
            AND ({conditions})""".format(
                primary=connection.EscapeIdentifier(cls._PRIMARY_KEY),
                record_key=connection.EscapeIdentifier(cls.RecordKey()),
                fields=cursor._StringFields(fields, field_escape),
                table=connection.EscapeField(cls.TableName()),
                tables=cursor._StringTable(tables, field_escape),
                conditions=cursor._StringConditions(conditions, field_escape),
            )
            records = cursor.ExecuteSelect(
                query,
                cursor._StringOrder(order, field_escape),
                cursor._StringLimit(limit, offset or 0),
                yield_unlimited_total_first,
            )
        if yield_unlimited_total_first:
            yield records.affected
        # turn sqltalk rows into model
        records = [cls(connection, record) for record in list(records)]
        yield from records
        if cacheable:
            list(cls._cacheListPreseed(records))

    @classmethod
    def Versions(cls, connection, identifier, conditions="1"):
        """Yields all versions for a given record identifier.

        Arguments:
          @ connection: sqltalk.connection
            Database connection to use.
          % conditions: str
            Optional query portion that will be used to limit the list of results

        Yields:
          Record: One for each stored version for the identifier.
        """
        if isinstance(conditions, (list, tuple)):
            conditions = " AND ".join(conditions)
        safe_id = connection.EscapeLiteral(identifier)
        with connection as cursor:
            records = cursor.Select(
                table=cls.TableName(),
                conditions="%s = %s AND (%s)"
                % (
                    connection.EscapeIdentifier(cls.RecordKey()),
                    safe_id,
                    conditions or "1",
                ),
            )
        for record in records:
            yield cls(connection, record)

    # ############################################################################
    # Private methods to control VersionedRecord behaviour
    #
    @classmethod
    def _NextRecordKey(cls, cursor):
        """Returns the next record key to use, the previous (or zero) plus one."""
        return (cls._MaxRecordKey(cursor) or 0) + 1

    @classmethod
    def _MaxRecordKey(cls, cursor):
        """Returns the currently largest record key value."""
        last_key = cursor.Select(
            table=cls.TableName(),
            fields=cls.RecordKey(),
            order=[(cls.RecordKey(), True)],
            limit=1,
        )
        if last_key:
            return last_key[0][cls.RecordKey()]

    def _PreCreate(self, cursor):
        """Attaches a RecordKey to the Record if it doens't have one already.

        Before we create a new record, we need to acquire the next-in-line RecordKey
        if none has been provided. If one has been provided, we'll use that one.
        """
        if self.identifier is None:
            self.identifier = self._NextRecordKey(cursor)

    def _PreSave(self, cursor):
        """Before saving a record, reset the primary key value.

        This assures that we will not have a primary key conflict, though it does
        assume an AutoIncrement primary key field.
        """
        super()._PreSave(cursor)
        difference = self._Changes()
        if difference:
            self.key = None

    def _RecordUpdate(self, cursor):
        """All updates are handled as new inserts for the same Record Key."""
        difference = self._Changes()
        if difference:
            self._RecordCreate(cursor)

    # Pylint falsely believes this property is overwritten by its setter later on.
    # pylint: disable=E0202
    @property
    def identifier(self):
        """Returns the value of the version field of the record.

        This is used for the Save/Update methods, where foreign relations should be
        stored by their primary key.
        """
        return self.get(self.RecordKey())

    # pylint: enable=E0202

    # Pylint doesn't understand property setters at all.
    # pylint: disable=E0102, E0202, E1101
    @identifier.setter
    def identifier(self, value):
        """Sets the value of the primary key."""
        self[self.RecordKey()] = value

    # pylint: enable=E0102, E0202, E1101


class MongoRecord(BaseRecord):
    """Abstraction of MongoDB collection records (acknowledged CRUD)."""

    _PRIMARY_KEY = "_id"
    _CONNECTOR = "mongo"

    @classmethod
    def Collection(cls, connection):
        """Use the database API rather than colliding with database attributes."""
        return connection.get_collection(cls.TableName())

    @classmethod
    def _PrimaryFilter(cls, value):
        if value is None:
            raise ValueError("MongoDB primary key cannot be None")
        # Explicit $eq means a supplied mapping cannot become a query operator.
        return {cls._PRIMARY_KEY: {"$eq": value}}

    @classmethod
    def _PrimaryFilters(cls, value):
        """Try exact native identity first, then an ObjectId URL representation."""
        yield cls._PrimaryFilter(value)
        if cls._PRIMARY_KEY == "_id":
            from bson.objectid import ObjectId

            if isinstance(value, (str, bytes)) and ObjectId.is_valid(value):
                yield cls._PrimaryFilter(ObjectId(value))

    @staticmethod
    def _RequireAcknowledged(collection):
        if not collection.write_concern.acknowledged:
            raise DatabaseError("MongoRecord requires acknowledged writes")

    @classmethod
    def Create(cls, connection, record):
        record = cls(connection, record, run_init_hook=False)
        if record._PreCreate(None) is False:
            return False
        record._StoreRecord(create=True)
        record._PostCreate(None)
        return record

    @classmethod
    def DeletePrimary(cls, connection, pkey_value):
        collection = cls.Collection(connection)
        cls._RequireAcknowledged(collection)
        for selector in cls._PrimaryFilters(pkey_value):
            if collection.delete_one(selector).deleted_count:
                break

    @classmethod
    def FromPrimary(cls, connection, pkey_value):
        collection = cls.Collection(connection)
        for selector in cls._PrimaryFilters(pkey_value):
            record = collection.find_one(selector)
            if record is not None:
                return cls(connection, record)
        raise NotExistError(
            f"There is no {cls.__name__!r} for primary key {pkey_value!r}"
        )

    @classmethod
    def List(cls, connection, conditions=None):
        records = cls.Collection(connection).find(
            {} if conditions is None else conditions
        )
        try:
            for record in records:
                yield cls(connection, record)
        finally:
            records.close()

    def Save(self):
        if self._PreSave(None) is False:
            return False
        # Compare complete documents, including deliberately removed fields.
        if self._DataRecord() != self._record:
            self._StoreRecord()
        self._PostSave(None)
        return self

    def _StoreRecord(self, create=False):
        collection = self.Collection(self.connection)
        self._RequireAcknowledged(collection)
        values = self._DataRecord()
        if self._PRIMARY_KEY != "_id" and values.get(self._PRIMARY_KEY) is None:
            raise ValueError("Missing MongoDB primary key: %s" % self._PRIMARY_KEY)
        if create:
            if "_id" in values:
                if values["_id"] is None:
                    # Match PyMongo's generated-id behavior for a missing ID.
                    del values["_id"]
            result = collection.insert_one(values)
            self["_id"] = result.inserted_id
        else:
            # Physical identity is immutable. Use the original stored identity,
            # never the possibly edited current primary key.
            if "_id" in self._record:
                original_id = self._record["_id"]
                if "_id" not in values or original_id != values["_id"]:
                    raise ValueError("MongoDB _id cannot be changed or removed")
                selector = {"_id": {"$eq": original_id}}
            else:
                if self._PRIMARY_KEY not in self._record or self._PRIMARY_KEY == "_id":
                    raise ValueError(
                        "Cannot save a MongoRecord without its original key"
                    )
                selector = self._PrimaryFilter(self._record[self._PRIMARY_KEY])
            result = collection.replace_one(selector, values, upsert=False)
            if not result.matched_count:
                raise NotExistError("The MongoDB record no longer exists")
        self._record = copy.deepcopy(self._DataRecord())


def RecordTableNames():
    """Yields Record subclasses that have been defined outside this module.

    This is necessary to accurately perform automatic loading of foreign elements.
    There is one requirement to this, and that's that all subclasses of Record
    are loaded in memory by the time the first Record is instantiated, because
    this function will only be called once by default.
    """

    def GetSubTypes(cls, seen=None):
        """Recursively and depth-first retrieve subclasses of a given type."""
        seen = seen or set()
        # Pylint mistakenly believes there is no method __subclasses__
        # pylint: disable=E1101
        for sub in cls.__subclasses__():
            # pylint: enable=E1101
            if sub not in seen:
                seen.add(sub)
                yield sub
                yield from GetSubTypes(sub, seen)

    for cls in GetSubTypes(BaseRecord):
        # Do not yield subclasses defined in this module
        if cls.__module__ != __name__:
            yield cls.TableName(), cls


class CachedPage:
    """Abstraction class for the cached Pages table in the database."""

    MAXAGE = 61

    @classmethod
    def Clean(cls, connection, maxage=None):
        """Deletes all cached pages that are older than MAXAGE.

        An optional 'maxage' integer can be specified instead of MAXAGE.
        """
        with connection as cursor:
            cursor.Execute(
                """delete
        from
          %s
        where
          %s > %d
          """
                % (
                    connection.EscapeField(cls.TableName()),
                    cursor.AgeSeconds("created"),
                    (cls.MAXAGE if maxage is None else maxage),
                )
            )

    @classmethod
    def FromSignature(cls, connection, maxage, name, modulename, args, kwargs):
        """Returns a cached page from the given signature."""
        with connection as cursor:
            cache = cursor.Execute(
                """select
          data,
          %s as age,
          creating
        from
          %s
        where
          %s < %d AND
          name = %s AND
          modulename = %s AND
          args = %s AND
          kwargs = %s
          order by age asc, created desc
          limit 1
          """
                % (
                    cursor.AgeSeconds("created"),
                    connection.EscapeField(cls.TableName()),
                    cursor.AgeSeconds("created"),
                    (cls.MAXAGE if maxage is None else maxage),
                    connection.EscapeLiteral(name),
                    connection.EscapeLiteral(modulename),
                    connection.EscapeLiteral(args),
                    connection.EscapeLiteral(kwargs),
                )
            )

        if cache:
            if cache[0]["creating"] is not None:
                raise CurrentlyWorking(cache[0]["age"])
            return cls(connection, cache[0])
        else:
            raise cls.NotExistError("No cached data found")
