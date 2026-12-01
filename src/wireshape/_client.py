"""The typed HTTP client."""

from __future__ import annotations

import enum
import os
from collections.abc import Sequence
from types import TracebackType
from typing import Any, Final, Self, cast, overload

import pydantic
import requests
from pydantic import TypeAdapter
from pydantic_core import to_json

from ._config import Config, JsonPath, find_pyproject_config, load_config
from ._overrides import Resolver
from .errors import HTTPStatusError, ResponseShapeError, ResponseValidationError

__all__ = ["DEFAULT", "Client"]

type ConfigSource = Config | str | os.PathLike[str] | None


class _Default(enum.Enum):
    DEFAULT = "DEFAULT"

    def __repr__(self) -> str:
        return "DEFAULT"


DEFAULT: Final = _Default.DEFAULT
"""Sentinel for per-call ``unwrap``/``wrap``: use the client's configured value."""

type UnwrapArg = Sequence[str | int] | _Default | None
type WrapArg = Sequence[str] | _Default | None

#: Parses any JSON, raising ``pydantic.ValidationError`` on malformed input.
_ANY_JSON: TypeAdapter[Any] = TypeAdapter(Any)


_MISSING: Final = object()


def _child(value: object, step: str | int) -> object:
    """``value[step]`` for JSON objects/arrays, or ``_MISSING``."""
    if isinstance(step, str) and isinstance(value, dict):
        return cast("dict[str, object]", value).get(step, _MISSING)
    if isinstance(step, int) and isinstance(value, list):
        items = cast("list[object]", value)
        return items[step] if -len(items) <= step < len(items) else _MISSING
    return _MISSING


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
            ``[tool.wireshape]`` table of the nearest ``pyproject.toml`` is
            used if there is one. Pass ``Config()`` to disable overrides.
        profile: Name of a ``[profiles.<name>]`` table to layer over the base
            config, e.g. one per API version.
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
        profile: str | None = None,
        session: requests.Session | None = None,
        raise_for_status: bool = True,
        timeout: float | tuple[float, float] | None = None,
    ) -> None:
        self.base_url = base_url
        self.config = _resolve_config(config)
        self.profile = profile
        resolved = self.config.resolve(profile)
        self.unwrap: JsonPath = resolved.unwrap
        self.wrap: tuple[str, ...] = resolved.wrap
        self.session = session if session is not None else requests.Session()
        self.raise_for_status = raise_for_status
        self.timeout = timeout
        self._owns_session = session is None
        self._resolver = Resolver(resolved)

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

    def dump(self, body: object, *, wrap: WrapArg = DEFAULT) -> bytes:
        """Serialize ``body`` to JSON as a request would: overrides applied,
        then nested under the ``wrap`` keys."""
        value = self._resolver.convert(body)
        for key in reversed(self._path(wrap, self.wrap)):
            value = {key: value}
        return to_json(value, by_alias=True)

    def load[T](self, data: str | bytes, response: type[T], *, unwrap: UnwrapArg = DEFAULT) -> T:
        """Parse JSON ``data`` into ``response`` as a request would: the
        ``unwrap`` path is followed first, then overrides are applied.

        Raises ``pydantic.ValidationError`` or :class:`ResponseShapeError`.
        """
        return self._decode(data, response, self._path(unwrap, self.unwrap), None)

    def _decode[T](
        self,
        data: str | bytes,
        response: type[T],
        path: JsonPath,
        resp: requests.Response | None,
    ) -> T:
        adapter = self._resolver.adapter(response)
        if not path:
            return adapter.validate_json(data)
        value = _ANY_JSON.validate_json(data)
        for depth, step in enumerate(path):
            value = _child(value, step)
            if value is _MISSING:
                raise ResponseShapeError(path, depth, resp)
        # Re-encode instead of validate_python so that JSON-mode semantics
        # (e.g. strict models parsing ISO date strings) stay identical.
        return adapter.validate_json(to_json(value))

    @staticmethod
    def _path[S: str | int](
        arg: Sequence[S] | _Default | None, default: tuple[S, ...]
    ) -> tuple[S, ...]:
        if arg is DEFAULT:
            return default
        return () if arg is None else tuple(arg)

    # -- requests ---------------------------------------------------------

    @overload
    def request[T](
        self,
        method: str,
        url: str,
        *,
        response: type[T],
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T: ...
    @overload
    def request(
        self,
        method: str,
        url: str,
        *,
        response: None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> requests.Response: ...
    def request[T](
        self,
        method: str,
        url: str,
        *,
        response: type[T] | None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        """Send a request.

        ``body`` (a model, or anything pydantic can serialize) is sent as JSON,
        nested under the ``wrap`` keys. When ``response`` is given, the JSON
        response body is unwrapped along the ``unwrap`` path and validated
        into it; otherwise the raw ``requests.Response`` is returned untouched.
        ``unwrap``/``wrap`` default to the client's config; pass ``None`` to
        disable them for one call. Remaining keyword arguments go straight to
        ``requests.Session.request``.
        """
        return self._send(method, url, response, body, unwrap, wrap, kwargs)

    def _send(
        self,
        method: str,
        url: str,
        response: type[Any] | None,
        body: object,
        unwrap: UnwrapArg,
        wrap: WrapArg,
        kwargs: dict[str, Any],
    ) -> Any:
        if body is not None:
            if "json" in kwargs or "data" in kwargs:
                raise TypeError("pass either 'body' or 'json'/'data', not both")
            kwargs["data"] = self.dump(body, wrap=wrap)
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
            return self._decode(resp.content, response, self._path(unwrap, self.unwrap), resp)
        except pydantic.ValidationError as exc:
            raise ResponseValidationError(resp, exc) from exc

    def _url(self, url: str) -> str:
        if self.base_url is None or "://" in url:
            return url
        return f"{self.base_url.rstrip('/')}/{url.lstrip('/')}"

    # -- verbs ------------------------------------------------------------

    @overload
    def get[T](
        self, url: str, *, response: type[T], unwrap: UnwrapArg = DEFAULT, **kwargs: Any
    ) -> T: ...
    @overload
    def get(
        self, url: str, *, response: None = None, unwrap: UnwrapArg = DEFAULT, **kwargs: Any
    ) -> requests.Response: ...
    def get[T](
        self,
        url: str,
        *,
        response: type[T] | None = None,
        unwrap: UnwrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        return self._send("GET", url, response, None, unwrap, DEFAULT, kwargs)

    @overload
    def delete[T](
        self, url: str, *, response: type[T], unwrap: UnwrapArg = DEFAULT, **kwargs: Any
    ) -> T: ...
    @overload
    def delete(
        self, url: str, *, response: None = None, unwrap: UnwrapArg = DEFAULT, **kwargs: Any
    ) -> requests.Response: ...
    def delete[T](
        self,
        url: str,
        *,
        response: type[T] | None = None,
        unwrap: UnwrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        return self._send("DELETE", url, response, None, unwrap, DEFAULT, kwargs)

    @overload
    def post[T](
        self,
        url: str,
        *,
        response: type[T],
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T: ...
    @overload
    def post(
        self,
        url: str,
        *,
        response: None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> requests.Response: ...
    def post[T](
        self,
        url: str,
        *,
        response: type[T] | None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        return self._send("POST", url, response, body, unwrap, wrap, kwargs)

    @overload
    def put[T](
        self,
        url: str,
        *,
        response: type[T],
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T: ...
    @overload
    def put(
        self,
        url: str,
        *,
        response: None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> requests.Response: ...
    def put[T](
        self,
        url: str,
        *,
        response: type[T] | None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        return self._send("PUT", url, response, body, unwrap, wrap, kwargs)

    @overload
    def patch[T](
        self,
        url: str,
        *,
        response: type[T],
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T: ...
    @overload
    def patch(
        self,
        url: str,
        *,
        response: None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> requests.Response: ...
    def patch[T](
        self,
        url: str,
        *,
        response: type[T] | None = None,
        body: object = None,
        unwrap: UnwrapArg = DEFAULT,
        wrap: WrapArg = DEFAULT,
        **kwargs: Any,
    ) -> T | requests.Response:
        return self._send("PATCH", url, response, body, unwrap, wrap, kwargs)
