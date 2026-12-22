#!/usr/bin/python3
"""This module contains a set of classes which can be used in a multi-facet
environment like a web-application to maintain knowledge about the origin of
strings. It also functions as a system that allows for mixing strings of various
origins and to make them safe for the requested enviroment.

Currently the goal is to verify that strings never create unintended issues like
cross site scripting, json injection and similar.

The premise is that all strings coming from the web-user, eg form inputs,
headers, remote api's, database fields and config files are unsafe by definition
 and that all consumers of strings upgrade to their respective safe string
 variant at ingestion.

Consumers like template parsers know what the intended working environment for a
 string is going to be, eg, html. And thus can decide on escaping if the handed
 object is not of a type known to be safe for that environment.

Additions of unsafe types to a safe type automatically escape up to the safe
type. Handy escape() functions are present to do manual escaping if required.
"""

# TODO: logger, dont output Enters
# bash injection
# mysql escaping
__author__ = "Jan Klopper (jan@underdark.nl)"
__version__ = 0.1

import html
import json
import urllib.parse as urlparse
import re

# json encoder modules
import datetime
import uuid
import warnings


class Basesafestring(str):
    """Base safe string class
    This does not signal any safety against injection itself, use the child
    classes instead!
    """

    def __add__(self, other):
        """Adds a second string to this string, upgrading it in the process"""
        data = "".join(
            (  # do not use the __add__ since that creates a loop
                self,  # the original item
                self.__upgrade__(other),
            )
        )
        return self.__class__(data)

    def __upgrade__(self, other):
        """Upgrade a given object to be as safe, and in the same safety context as
        the current object"""
        if type(other) is self.__class__:  # same type, easy, lets add
            return other
        if isinstance(other, Basesafestring):  # lets unescape the other 'safe' type,
            otherdata = other.unescape(
                other
            )  # its escaping is not needed for his context
            return self.escape(str(otherdata))  # escape it using our context
        return self.escape(str(other))  # escape it using our context

    def __new__(cls, data, *, unsafe=False):
        return super().__new__(cls, cls.escape(str(data)) if unsafe else data)

    @classmethod
    def compose(cls, value):
        """Apply another encoding layer to the current representation."""
        return cls(str(value), unsafe=True)

    @classmethod
    def convert(cls, value):
        """Decode a safe-string value before encoding for the new context."""
        if type(value) is cls:
            return value
        if isinstance(value, Basesafestring):
            value = value.unescape(value)
        return cls(str(value), unsafe=True)

    def __str__(self):
        if self.__class__ is Basesafestring:
            raise NotImplementedError
        return super().__str__()

    def __repr__(self):
        if self.__class__ is Basesafestring:
            raise NotImplementedError
        return super().__repr__()

    def format(self, *args, **kwargs):
        args = list(map(self.__upgrade__, args))
        kwargs = {k: self.__upgrade__(v) for k, v in kwargs.items()}
        return self.__class__(super().format(*args, **kwargs))

    @classmethod
    def escape(cls, data):
        raise NotImplementedError

    @classmethod
    def unescape(cls, data):
        raise NotImplementedError

    def join(self, items):
        return self.__class__(super().join(self.__upgrade__(item) for item in items))


class SQLSAFE(Basesafestring):
    """Deprecated legacy SQL formatting; not a SQL injection defense.

    Use database-driver parameter binding for executable queries. This class
    retains historical MySQL-style formatting for migration only.
    """

    def __new__(cls, data, *, unsafe=False, values=None):
        if unsafe:
            if values is None:
                raise ValueError("Values should be a tuple")
            return cls.escape(str(data), values)
        return str.__new__(cls, data)

    CHARS_ESCAPE_DICT = {
        "\0": "\\0",
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\r": "\\r",
        "\x1a": "\\Z",
        '"': '\\"',
        "'": "\\'",
        "\\": "\\\\",
    }

    CHARS_UNESCAPE_DICT = {
        "\\0": "\0",
        "\\b": "\b",
        "\\t": "\t",
        "\\n": "\n",
        "\\r": "\r",
        "\\Z": "\x1a",
        '\\"': '"',
        "\\'": "'",
        "\\\\": "\\",
    }

    CHARS_ESCAPE_REGEX = re.compile(r"""[\0\b\t\n\r\x1a\"\'\\]""")
    CHARS_UNESCAPE_REGEX = re.compile(
        r"""((\\t)|(\\0)|(\\n)|(\\b)|(\\r)|(\\Z)|(\\")|(\\\\')|(\\\\\\))"""
    )
    PLACEHOLDERS_REGEX = re.compile(r"""\?+""")
    QUOTES_REGEX = re.compile(r"""([\"'])(?:(?=(\\?))\2.)*?\1""", re.DOTALL)

    def __upgrade__(self, other):
        """Legacy SQL concatenation; not safe for untrusted input."""
        if type(other) is self.__class__:
            return other
        warnings.warn(
            "SQLSAFE concatenation is deprecated; use database parameter binding",
            DeprecationWarning,
            stacklevel=2,
        )
        if isinstance(other, Basesafestring):
            return self.sanitize(str(other.unescape(other)))
        return self.sanitize(" " + str(other), with_quotes=False)

    @classmethod
    def sanitize(cls, value, with_quotes=True):
        index = 0
        escaped = ""
        if len(cls.CHARS_ESCAPE_REGEX.findall(value)) == 0:
            if not str.isdigit(value):
                if with_quotes:
                    return f"'{value}'"
                return value
            return value
        for m in cls.CHARS_ESCAPE_REGEX.finditer(value):
            escaped += value[index : m.span()[0]] + cls.CHARS_ESCAPE_DICT[m.group()]
            index = m.span()[1]
        escaped += value[index:]
        if not str.isdigit(escaped):
            if with_quotes:
                return f"'{escaped}'"
            return escaped
        return escaped

    @classmethod
    def escape(cls, sql, values):
        warnings.warn(
            "SQLSAFE is deprecated; use database parameter binding",
            DeprecationWarning,
            stacklevel=2,
        )
        x = 0
        escaped = ""
        if not isinstance(values, tuple):
            raise ValueError("Values should be a tuple")

        if len(cls.PLACEHOLDERS_REGEX.findall(sql)) != len(values):
            raise ValueError("Number of values does not match number of replacements")

        for index, m in enumerate(cls.PLACEHOLDERS_REGEX.finditer(sql)):
            escaped += sql[x : m.span()[0]] + cls.sanitize(str(values[index]))
            x = m.span()[1]
        escaped += sql[x:]
        return SQLSAFE(escaped)

    @classmethod
    def unescape(cls, value):
        if not isinstance(value, SQLSAFE):
            raise ValueError("Value must be an SQLSAFE instance")
        result = []
        index = 0
        while index < len(value):
            pair = value[index : index + 2]
            if pair in cls.CHARS_UNESCAPE_DICT:
                result.append(cls.CHARS_UNESCAPE_DICT[pair])
                index += 2
            else:
                result.append(value[index])
                index += 1
        return "".join(result)


# what follows are the actual useable classes that are safe in specific contexts
class Unsafestring(Basesafestring):
    """This class removes any escaping done"""

    @classmethod
    def escape(cls, data):
        return data

    @classmethod
    def unescape(cls, data):
        return data


class HTMLsafestring(Basesafestring):
    """HTML-encoded or explicitly trusted HTML; not safe for arbitrary sinks."""

    def __html__(self):
        """Expose the existing trusted HTML representation to compatible renderers."""
        return self

    @classmethod
    def escape(cls, data):
        return html.escape(data)

    @classmethod
    def unescape(cls, data):
        return html.unescape(data)


class JSONsafestring(Basesafestring):
    """JSON-encoded content; legacy string operations may produce fragments.

    Use from_value() or json.dumps() for complete JSON documents. JSON encoding
    alone does not make an arbitrary value safe to embed in an HTML script.
    """

    def __new__(cls, data, *, unsafe=False):
        if isinstance(data, str):
            data = cls.escape(str(data)) if unsafe else data
        else:
            data = json.dumps(data, cls=JsonEncoder)
        return super().__new__(cls, data)

    @classmethod
    def from_value(cls, value):
        """Serialize a Python value as a complete JSON document."""
        return cls(json.dumps(value, cls=JsonEncoder))

    @classmethod
    def escape(cls, data):
        return json.dumps(data, cls=JsonEncoder)

    @classmethod
    def unescape(cls, data):
        if not isinstance(data, str):
            raise TypeError
        return json.loads(data)


class JsonEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, datetime.datetime):
            return o.strftime("%F %T")
        if isinstance(o, datetime.date):
            return o.strftime("%F")
        if isinstance(o, datetime.time):
            return o.strftime("%T")
        if isinstance(o, uuid.UUID):
            return str(o)
        if hasattr(o, "__json__"):
            return str(o.__json__())
        if hasattr(o, "__html__"):
            return str(o.__html__())
        if hasattr(o, "__dict__"):
            return o.__dict__
        try:
            return super().default(o)
        except TypeError:
            return str(o)


class URLqueryargumentsafestring(Basesafestring):
    """This class signals that the content is URL query argument safe"""

    @classmethod
    def escape(cls, data):
        """Encode any non url argument chars"""
        return urlparse.quote_plus(data)

    @classmethod
    def unescape(cls, data):
        """Decode any encoded non url argument chars"""
        return urlparse.unquote_plus(data)


class URLpathsegmentsafestring(Basesafestring):
    """Percent-encode a URL path segment (not a complete path or query).

    WSGI servers may decode escaped slashes before routing; use a query
    argument or stable identifier for values containing path separators.
    """

    @classmethod
    def escape(cls, data):
        return urlparse.quote(data, safe="", encoding="utf-8", errors="strict")

    @classmethod
    def unescape(cls, data):
        return urlparse.unquote(data, encoding="utf-8", errors="strict")


class URLsafestring(Basesafestring):
    """Legacy URL normalization, not scheme/host validation or shell escaping.

    Validate complete destination URLs according to the consumer's policy.
    """

    @classmethod
    def escape(cls, data):
        """Drops everything that does not fit in a url

        Since urlparse does not filter out new line chars well do that ourselves

        http://www.ietf.org/rfc/rfc1738.txt
        http://www.ietf.org/rfc/rfc2396.txt
        http://www.ietf.org/rfc/rfc3986.txt
        https://tools.ietf.org/html/rfc3986#section-2 uri chars
        """
        if "\n" in data or "\r" in data:
            data = data.splitlines()[0]
        return urlparse.urlparse(data).geturl()

    @classmethod
    def unescape(cls, data):
        """Can't unremove non url elements so we'll just return the string"""
        return data


class EmailAddresssafestring(Basesafestring):
    """This class signals that the content is a safe Email address

    Its usefull when sending out emails or constructing email headers
    Email Header injection is subverted.
    """

    @classmethod
    def escape(cls, data):
        """Drops everything that does not fit in an email address"""
        regex = re.compile(
            r"""(
        [a-zA-Z0-9._%+-]+ # username
        @ # @ symbol
        ([a-zA-Z0-9.-]+) # domain name
        (\.[a-zA-Z]{2,63})(?![a-zA-Z]) # dot-something
    )""",
            re.VERBOSE,
        )
        match = regex.search(data)
        if match is None:
            raise ValueError("No email address found")
        return match.group()

    @classmethod
    def unescape(cls, data):
        """Can't unremove non address elements so we'll just return the string"""
        return data


class EmailHeadersafestring(Basesafestring):
    """This class signals that the content is a safe Email header

    Its usefull when sending out emails or constructing email headers."""

    @classmethod
    def escape(cls, data):
        """Drops everything that does not fit in a email header"""
        return data.replace("\n", "").replace("\r", "")

    @classmethod
    def unescape(cls, data):
        """Can't unremove non header elements so we'll just return the string"""
        return data
