"""Vendor-isolated ingestion sources (spec 7.1, D13, D17).

``SourceName`` is the closed list of sources; it matches the ``CHECK`` on
``config.asset_source_mappings.source_name`` and ``audit.job_runs.source_name``.
Adding a source needs a migration as well as a connector.
"""

from enum import StrEnum


class SourceName(StrEnum):
    COINGECKO = "coingecko"
    YAHOO_FINANCE = "yahoo_finance"
