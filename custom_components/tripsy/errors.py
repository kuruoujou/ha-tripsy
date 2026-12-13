"""Describe errors for logs without quoting Tripsy data."""

from __future__ import annotations


def describe(err: BaseException) -> str:
    """Name an error by its class, HTTP status and the field that failed to parse.

    Never the message: aiotripsy's messages can quote a response body, and a
    parse error quotes the value it couldn't read, which can be a person's name
    or email address.
    """
    parts = [type(err).__name__]
    if status := getattr(err, "status", None):
        parts.append(f"HTTP {status}")
    # aiotripsy chains mashumaro's parse error, which names the field and model.
    cause = err.__cause__
    field = getattr(cause, "field_name", None)
    holder = getattr(cause, "holder_class", None)
    if isinstance(field, str):
        parts.append(
            f"field {holder.__name__}.{field}" if isinstance(holder, type) else f"field {field}"
        )
    return ", ".join(parts)
