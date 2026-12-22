"""SQLTalk escaping contracts shared by the relational adapters.

A literal is a complete SQL value, never unquoted text. An identifier is
one name, not a path or SQL expression. Values in LIKE patterns need
an additional transformation before being quoted as SQL literals.
"""

from collections.abc import Iterable, Sequence

LIKE_ESCAPE = "!"


def EscapeIdentifier(name):
    """Quote one SQL identifier, without interpreting dots or wildcards."""
    if not isinstance(name, str):
        raise TypeError("Expected an SQL identifier string")
    if not name or "\x00" in name:
        raise ValueError("SQL identifiers must be nonempty and contain no NUL")
    return "`%s`" % name.replace("`", "``")


def EscapeField(field, multiple=False):
    """Legacy qualified-field, alias and wildcard interface."""
    if not field:
        return ""
    if isinstance(field, str):
        return ".".join(
            "*" if part == "*" else EscapeIdentifier(part) for part in field.split(".")
        )
    if not multiple and isinstance(field, tuple):
        return f"{EscapeField(field[0])} as {EscapeIdentifier(field[1])}"
    return map(EscapeField, field)


def ValidateLiteral(value):
    """Reject collections passed where one scalar SQL value is required."""
    if isinstance(value, Iterable) and not isinstance(
        value, (str, bytes, bytearray, memoryview)
    ):
        raise TypeError("Expected one SQL literal, not a collection")


def EscapeSequence(values, literal):
    """Escape a sequence of scalar values; return a list of complete literals.

    No surrounding parentheses or SQL expression are added (including for
    empty sequences). A string or binary value is not a sequence of values.
    """
    if not isinstance(values, Sequence) or isinstance(
        values, (str, bytes, bytearray, memoryview)
    ):
        raise TypeError("Expected a sequence of SQL values")
    return [literal(value) for value in values]


def EscapeValues(value, literal):
    """Legacy recursive list, tuple and dictionary interface."""
    if isinstance(value, dict):
        return {key: EscapeValues(item, literal) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [EscapeValues(item, literal) for item in value]
    return literal(value)


def EscapeLikePattern(value, literal, prefix=False, suffix=False):
    """Quote literal LIKE text with optional wildcard prefix and suffix.

    The returned SQL literal must be used with ESCAPE '!'.
    Database collation and LIKE comparison semantics still apply.
    """
    if not isinstance(value, str):
        raise TypeError("Expected LIKE text as a string")
    if "\x00" in value:
        raise ValueError("LIKE text must not contain NUL")
    value = (
        value.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    if prefix:
        value = "%" + value
    if suffix:
        value += "%"
    return literal(value)


class Escaping:
    """Common connection-side escaping API; adapter supplies EscapeLiteral."""

    EscapeIdentifier = staticmethod(EscapeIdentifier)
    EscapeField = staticmethod(EscapeField)

    def EscapeLiteral(self, value):
        raise NotImplementedError

    def EscapeSequence(self, values):
        return EscapeSequence(values, self.EscapeLiteral)

    def EscapeValues(self, obj):
        return EscapeValues(obj, self.EscapeLiteral)

    def EscapeLikePattern(self, value, prefix=False, suffix=False):
        return EscapeLikePattern(value, self.EscapeLiteral, prefix, suffix)
