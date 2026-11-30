"""Exceptions raised by trequests."""

from __future__ import annotations

import pydantic
import requests
from pydantic_core import ErrorDetails

type _Path = tuple[str | int, ...]


def format_path(path: _Path) -> str:
    """Render a JSON path as ``data.items[0].id``."""
    out = ""
    for step in path:
        out += f"[{step}]" if isinstance(step, int) else (f".{step}" if out else step)
    return out


__all__ = [
    "ConfigError",
    "HTTPStatusError",
    "ResponseShapeError",
    "ResponseValidationError",
    "TrequestsError",
]


class TrequestsError(Exception):
    """Base class for all trequests errors."""


class ConfigError(TrequestsError, ValueError):
    """The TOML configuration is invalid or does not match the models it targets."""


class HTTPStatusError(TrequestsError):
    """The server answered with a 4xx or 5xx status code."""

    def __init__(self, response: requests.Response) -> None:
        self.response = response
        self.status_code = response.status_code
        super().__init__(
            f"{response.status_code} {response.reason} for {response.request.method} {response.url}"
        )


class ResponseValidationError(TrequestsError):
    """The response body could not be parsed into the requested type."""

    def __init__(self, response: requests.Response, error: pydantic.ValidationError) -> None:
        self.response = response
        self.validation_error = error
        super().__init__(
            f"response from {response.request.method} {response.url} "
            f"did not match the expected type:\n{error}"
        )

    def errors(self) -> list[ErrorDetails]:
        """Shortcut for the underlying pydantic error details."""
        return self.validation_error.errors()


class ResponseShapeError(TrequestsError):
    """The response body has no value at the configured ``unwrap`` path."""

    def __init__(self, path: _Path, depth: int, response: requests.Response | None = None) -> None:
        self.path = path
        self.response = response
        reached = format_path(path[:depth]) or "the top level"
        where = (
            f"response from {response.request.method} {response.url}: "
            if response is not None
            else ""
        )
        super().__init__(
            f"{where}cannot unwrap {format_path(path)!r}: no {path[depth]!r} at {reached}"
        )
