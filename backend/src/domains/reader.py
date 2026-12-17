"""The read-only engine guard for domain repositories (D8, IP-0005 D-i).

Every domain repository takes its engine through ``reader_engine``, which
refuses any engine that does not connect as ``mcp_reader``. That role reads
only ``mart`` and its sessions are read-only, so a domain read can never
write or reach ``auth``, ``config``, ``audit`` or ``raw``.
"""

from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import MCP_READER_ROLE


class NotReaderEngineError(RuntimeError):
    """A domain repository was given an engine that is not ``mcp_reader``."""


def reader_engine(engine: AsyncEngine) -> AsyncEngine:
    if engine.url.username != MCP_READER_ROLE:
        raise NotReaderEngineError("domain repositories use only the mcp_reader engine")
    return engine
