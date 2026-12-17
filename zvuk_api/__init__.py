"""Small, dependency-free client for the Zvuk GraphQL API."""

from .client import (
    DeviceLimitExceeded,
    GraphQLError,
    ListeningItem,
    LyricLine,
    SessionConfig,
    Stream,
    ZvukAuthError,
    ZvukClient,
    ZvukError,
    ZvukHTTPError,
    load_operations,
)

__all__ = [
    "DeviceLimitExceeded",
    "GraphQLError",
    "ListeningItem",
    "LyricLine",
    "SessionConfig",
    "Stream",
    "ZvukAuthError",
    "ZvukClient",
    "ZvukError",
    "ZvukHTTPError",
    "load_operations",
]
