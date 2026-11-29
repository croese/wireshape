"""The typed HTTP client."""

from __future__ import annotations

import os
from types import TracebackType
from typing import Any, Self, overload

import pydantic
import requests
from pydantic_core import to_json

from ._config import Config, find_pyproject_config, load_config
from ._overrides import Resolver
from .errors import HTTPStatusError, ResponseValidationError

__all__ = ["Client"]

type ConfigSource = Config | str | os.PathLike[str] | None


def _resolve_config(config: ConfigSource) -> Config:
    if isinstance(config, Config):
        return config
    if config is not None:
        return load_config(config)
    return find_pyproject_config() or Config()


class Client:
    """A ``requests.Session`` wrapper that (de)serializes typed bodies.

    Args:
        base_url: Prefix for relative request URLs. Absolute URLs bypass it.
        config: A :class:`Config`, or a path to a TOML file. When omitted, the
            ``[tool.trequests]`` table of the nearest ``pyproject.toml`` is
            used if there is one. Pass ``Config()`` to disable overrides.
        session: An existing session to use. It is *not* closed by
            :meth:`close` unless the client created it.
        raise_for_status: Raise :class:`HTTPStatusError` on 4xx/5xx responses.
        timeout: Default timeout for every request (overridable per call).
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        config: ConfigSource = None,
        session: requests.Session | None = None,
        raise_for_status: bool = True,
        timeout: float | tuple[float, float] | None = None,
    ) -> None:
        self.base_url = base_url
        self.config = _resolve_config(config)
        self.session = session if session is not None else requests.Session()
        self.raise_for_status = raise_for_status
        self.timeout = timeout
        self._owns_session = session is None
        self._resolver = Resolver(self.config)

    # -- lifecycle --------------------------------------------------------

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # -- serialization helpers --------------------------------------------

    def dump(self, body: object) -> bytes:
        """Serialize ``body`` to JSON with the configured overrides applied."""
        return to_json(self._resolver.convert(body), by_alias=True)

    def load[T](self, data: str | bytes, response: type[T]) -> T:
        """Parse JSON ``data`` into ``response`` with the configured overrides applied."""
        return self._resolver.adapter(response).validate_json(data)

    # -- requests ---------------------------------------------------------

    @overload
    def request[T](
        self, method: str, url: str, *, response: type[T], body: object = None, **kwargs: Any
    ) -> T: ...
    @overload
    def request(
        self, method: str, url: str, *, response: None = None, body: object = None, **kwargs: Any
    ) -> requests.Response: ...
    def request[T](
        self,
        method: str,
        url: str,
        *,
        response: type[T] | None = None,
        body: object = None,
        **kwargs: Any,
    ) -> T | requests.Response:
        """Send a request.

        ``body`` (a model, or anything pydantic can serialize) is sent as JSON.
        When ``response`` is given the JSON response body is validated into it
        and returned; otherwise the raw ``requests.Response`` is returned.
        Remaining keyword arguments go straight to ``requests.Session.request``.
        """
        return self._send(method, url, response, body, kwargs)

    def _send(
        self,
        method: str,
        url: str,
        response: type[Any] | None,
        body: object,
        kwargs: dict[str, Any],
    ) -> Any:
        if body is not None:
            if "json" in kwargs or "data" in kwargs:
                raise TypeError("pass either 'body' or 'json'/'data', not both")
            kwargs["data"] = self.dump(body)
            headers = dict(kwargs.get("headers") or {})
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
            kwargs["headers"] = headers
        if self.timeout is not None:
            kwargs.setdefault("timeout", self.timeout)

        resp = self.session.request(method, self._url(url), **kwargs)

        if self.raise_for_status and resp.status_code >= 400:
            raise HTTPStatusError(resp)
        if response is None:
            return resp
        try:
            return self.load(resp.content, response)
        except pydantic.ValidationError as exc:
            raise ResponseValidationError(resp, exc) from exc

    def _url(self, url: str) -> str:
        if self.base_url is None or "://" in url:
            return url
        return f"{self.base_url.rstrip('/')}/{url.lstrip('/')}"

    # -- verbs ------------------------------------------------------------

    @overload
    def get[T](self, url: str, *, response: type[T], **kwargs: Any) -> T: ...
    @overload
    def get(self, url: str, *, response: None = None, **kwargs: Any) -> requests.Response: ...
    def get[T](
        self, url: str, *, response: type[T] | None = None, **kwargs: Any
    ) -> T | requests.Response:
        return self._send("GET", url, response, None, kwargs)

    @overload
    def delete[T](self, url: str, *, response: type[T], **kwargs: Any) -> T: ...
    @overload
    def delete(self, url: str, *, response: None = None, **kwargs: Any) -> requests.Response: ...
    def delete[T](
        self, url: str, *, response: type[T] | None = None, **kwargs: Any
    ) -> T | requests.Response:
        return self._send("DELETE", url, response, None, kwargs)

    @overload
    def post[T](self, url: str, *, response: type[T], body: object = None, **kwargs: Any) -> T: ...
    @overload
    def post(
        self, url: str, *, response: None = None, body: object = None, **kwargs: Any
    ) -> requests.Response: ...
    def post[T](
        self, url: str, *, response: type[T] | None = None, body: object = None, **kwargs: Any
    ) -> T | requests.Response:
        return self._send("POST", url, response, body, kwargs)

    @overload
    def put[T](self, url: str, *, response: type[T], body: object = None, **kwargs: Any) -> T: ...
    @overload
    def put(
        self, url: str, *, response: None = None, body: object = None, **kwargs: Any
    ) -> requests.Response: ...
    def put[T](
        self, url: str, *, response: type[T] | None = None, body: object = None, **kwargs: Any
    ) -> T | requests.Response:
        return self._send("PUT", url, response, body, kwargs)

    @overload
    def patch[T](self, url: str, *, response: type[T], body: object = None, **kwargs: Any) -> T: ...
    @overload
    def patch(
        self, url: str, *, response: None = None, body: object = None, **kwargs: Any
    ) -> requests.Response: ...
    def patch[T](
        self, url: str, *, response: type[T] | None = None, body: object = None, **kwargs: Any
    ) -> T | requests.Response:
        return self._send("PATCH", url, response, body, kwargs)
