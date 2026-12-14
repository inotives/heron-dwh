"""``SessionIdRedactor``: MCP session ids never reach log records (no database)."""

import logging
from uuid import uuid4

import pytest

from src.mcp_app import SessionIdRedactor


def _record(msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord(
        "mcp.server.streamable_http_manager", logging.INFO, "", 0, msg, args, None
    )


@pytest.mark.parametrize(
    ("msg", "args", "expected"),
    [
        (
            "Created new transport with session ID: {}",
            (),
            "Created new transport with session ID: [redacted]",
        ),
        ("Terminating session: {}", (), "Terminating session: [redacted]"),
        (
            "Rejected request with unknown or expired session ID: {} with spaces",
            (),
            "Rejected request with unknown or expired session ID: [redacted]",
        ),
        (
            "Rejecting request for session %s: credential does not match",
            ("client-value",),
            "Rejecting request for session [redacted] credential does not match",
        ),
    ],
)
def test_session_ids_are_redacted(msg: str, args: tuple, expected: str) -> None:
    record = _record(msg.format(uuid4().hex), *args)
    assert SessionIdRedactor().filter(record) is True
    assert record.getMessage() == expected


def test_record_without_session_id_is_unchanged() -> None:
    record = _record("StreamableHTTP session manager started")
    assert SessionIdRedactor().filter(record) is True
    assert (record.msg, record.args) == ("StreamableHTTP session manager started", ())


def test_malformed_record_does_not_raise() -> None:
    record = _record("bad %d", "x")
    assert SessionIdRedactor().filter(record) is True
    assert (record.msg, record.args) == ("bad %d", ("x",))
