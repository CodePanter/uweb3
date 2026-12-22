"""Shared SQLTalk identifier and query fragment helpers.

Conditions are trusted SQL fragments, not values. Escape untrusted values
using the connection or the native parameter API.
"""

# Retain the previous shared module's public import.
from .escaping import LIKE_ESCAPE


class QueryBuilder:
    def LikeCondition(self, field, value, prefix=False, suffix=False):
        """Build a LIKE predicate for literal text, never raw wildcard input."""
        if not isinstance(field, str):
            raise TypeError("Expected a qualified column name")
        name = ".".join(
            self.connection.EscapeIdentifier(part) for part in field.split(".")
        )
        return "{} LIKE {} ESCAPE '{}'".format(
            name,
            self.connection.EscapeLikePattern(value, prefix, suffix),
            LIKE_ESCAPE,
        )

    @staticmethod
    def _StringConditions(conditions, _unused_field_escape):
        if not conditions:
            return "1"
        elif not isinstance(conditions, str):
            return " AND ".join(conditions)
        return conditions

    @staticmethod
    def _StringFields(fields, field_escape):
        if fields is None:
            return "*"
        elif isinstance(fields, str):
            return field_escape(fields)
        return ", ".join(field_escape(fields, True))

    @staticmethod
    def _StringGroup(group, field_escape):
        if group is None:
            return ""
        elif isinstance(group, str):
            return "GROUP BY " + field_escape(group)
        return "GROUP BY " + ", ".join(field_escape(group, True))

    @staticmethod
    def _StringLimit(limit, offset):
        if limit is None:
            return ""
        if limit < 0 or (offset is not None and offset < 0):
            raise ValueError("limit and offset must be nonnegative")
        if offset:
            return "LIMIT %d OFFSET %d" % (limit, offset)
        return "LIMIT %d" % limit

    @staticmethod
    def _StringOrder(order, field_escape):
        if not order:
            return ""
        orders = []
        for rule in order:
            if isinstance(rule, str):
                orders.append(field_escape(rule))
            else:
                orders.append(
                    "{} {}".format(field_escape(rule[0]), ("", "DESC")[rule[1]])
                )
        return "ORDER BY " + ", ".join(orders)

    @staticmethod
    def _StringTable(table, field_escape):
        if isinstance(table, str):
            return field_escape(table)
        return ", ".join(field_escape(table, True))

    def NoEscapeField(self, field, multiple=False):
        """Returns a SQL unescaped field or table name.

        Set multiple = True if field is a tuple of names to be returned.
        If multiple = False, and a tuple is encountered `field` as `name` will be
          returned where the second part of the tuple is the `name` part.
        """
        if not field:
            return ""
        if isinstance(field, str):
            return field
        elif not multiple and isinstance(field, tuple):
            return f"{field[0]} as {field[1]}"
        return map(self.NoEscapeField, field)

    def _SelectQuery(
        self,
        table,
        fields=None,
        conditions=None,
        group=None,
        escape=True,
        distinct=False,
    ):
        field_escape = self.connection.EscapeField if escape else self.NoEscapeField
        return "SELECT {}{} FROM {} WHERE {} {}".format(
            "DISTINCT " if distinct else "",
            self._StringFields(fields, field_escape),
            self._StringTable(table, field_escape),
            self._StringConditions(conditions, field_escape),
            self._StringGroup(group, field_escape),
        )
