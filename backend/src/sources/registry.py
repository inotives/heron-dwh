"""SourceRegistry: maps a ``SourceName`` to its connector (spec 7.1).

The worker builds a source only from this registry, with only the settings
that source needs: the CoinGecko key and test-only base URL go to CoinGecko
alone.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from src.sources import SourceName
from src.sources.base import BaseSource, CatalogueSource
from src.sources.coingecko.connector import DEFAULT_BASE_URL, CoinGeckoSource
from src.sources.yahoo_finance.connector import YahooFinanceSource


@dataclass(frozen=True)
class SourceOptions:
    """Per-run vendor options, from the worker's environment."""

    coingecko_api_key: str = ""
    coingecko_base_url: str = ""


Source = BaseSource | CatalogueSource


def _coingecko(options: SourceOptions) -> Source:
    return CoinGeckoSource(
        api_key=options.coingecko_api_key,
        base_url=options.coingecko_base_url or DEFAULT_BASE_URL,
    )


def _yahoo_finance(options: SourceOptions) -> Source:
    return YahooFinanceSource()


class SourceRegistry:
    _factories: ClassVar[dict[SourceName, Callable[[SourceOptions], Source]]] = {
        SourceName.COINGECKO: _coingecko,
        SourceName.YAHOO_FINANCE: _yahoo_finance,
    }

    @classmethod
    def names(cls) -> list[SourceName]:
        return list(cls._factories)

    @classmethod
    def create(cls, name: SourceName, options: SourceOptions) -> Source:
        return cls._factories[name](options)

    @classmethod
    def connector(cls, name: SourceName) -> type[Source]:
        return {
            SourceName.COINGECKO: CoinGeckoSource,
            SourceName.YAHOO_FINANCE: YahooFinanceSource,
        }[name]
