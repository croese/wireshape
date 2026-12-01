"""Loading and validating the TOML field-override configuration."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from .errors import ConfigError

__all__ = [
    "Config",
    "FieldOverride",
    "ModelOverrides",
    "Profile",
    "ResolvedConfig",
    "find_pyproject_config",
    "load_config",
]

#: Constraint keys that map 1:1 onto ``pydantic.Field`` keyword arguments.
CONSTRAINT_KEYS = ("gt", "ge", "lt", "le", "multiple_of", "min_length", "max_length", "pattern")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


#: A path into JSON: string steps index objects, integer steps index arrays.
type JsonPath = tuple[str | int, ...]


class FieldOverride(_Strict):
    """Overrides for a single model field.

    Only keys that are present in the TOML take effect; everything else keeps the
    behaviour declared in code.
    """

    alias: str | None = None
    """JSON key used both when sending and receiving (``path`` takes precedence
    when receiving)."""

    path: JsonPath | None = None
    """Where to read the value from when receiving, e.g. ``["ids", "empId"]``.
    Receive-only: when sending, the field uses ``alias`` or its own name."""

    aliases: tuple[str | JsonPath, ...] | None = None
    """Extra keys (or nested paths) to accept when receiving, tried in order
    after the field's normal key. Receive-only."""

    required: bool | None = None
    """``false`` makes a required field optional (defaulting to ``None`` unless
    ``default`` is given); ``true`` removes the code-declared default."""

    default: Any = None
    """New default value. TOML has no null, so presence of the key is what counts."""

    exclude: Literal["send", "receive", "both"] | None = None
    """``send``: never serialized into request bodies. ``receive``: ignored in
    responses (the field must then have a default). ``both``: both."""

    format: str | None = None
    """``strptime``/``strftime`` format for ``date``, ``datetime`` or ``time`` fields."""

    gt: int | float | None = None
    ge: int | float | None = None
    lt: int | float | None = None
    le: int | float | None = None
    multiple_of: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None

    @property
    def has_default(self) -> bool:
        return "default" in self.model_fields_set

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.required and self.has_default:
            raise ValueError("'required = true' cannot be combined with 'default'")
        if self.path is not None and not _is_field_path(self.path):
            raise ValueError("'path' must be non-empty and start with a key (a string)")
        if self.aliases is not None:
            if not self.aliases:
                raise ValueError("'aliases' must not be empty")
            for entry in self.aliases:
                if not isinstance(entry, str) and not _is_field_path(entry):
                    raise ValueError(
                        "each entry in 'aliases' must be a key or a non-empty path "
                        "that starts with a key"
                    )
        return self

    def set_keys(self) -> dict[str, Any]:
        """Only the keys that were explicitly given."""
        return self.model_dump(include=self.model_fields_set)


def _is_field_path(path: JsonPath) -> bool:
    return bool(path) and isinstance(path[0], str)


class ModelOverrides(_Strict):
    """Overrides for one model, keyed by Python field name."""

    fields: dict[str, FieldOverride] = {}


class Profile(_Strict):
    """One layer of configuration: model overrides plus envelope handling."""

    models: dict[str, ModelOverrides] = {}

    unwrap: JsonPath | None = None
    """Path to the payload inside every response body. ``[]`` disables."""

    wrap: tuple[str, ...] | None = None
    """Keys to nest every request body under, outermost first. ``[]`` disables."""


class Config(Profile):
    """Parsed wireshape configuration.

    The top-level tables form the base layer. Each entry in ``profiles`` is a
    further layer applied on top when that profile is selected (see
    :meth:`resolve`).

    ``models`` is keyed by fully qualified class name (``"myapp.models.User"``),
    by qualified name (``"Outer.User"``) or by bare class name (``"User"``).
    Within one layer the most specific matching entry wins.
    """

    profiles: dict[str, Profile] = {}

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, source: str = "<mapping>") -> Config:
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ConfigError(f"invalid wireshape config in {source}:\n{exc}") from exc

    def resolve(self, profile: str | None = None) -> ResolvedConfig:
        """The effective configuration with ``profile`` layered over the base."""
        layers: list[Profile] = [self]
        if profile is not None:
            if profile not in self.profiles:
                known = ", ".join(sorted(self.profiles)) or "none defined"
                raise ConfigError(f"unknown profile {profile!r} (available: {known})")
            layers.append(self.profiles[profile])
        unwrap: JsonPath = ()
        wrap: tuple[str, ...] = ()
        for layer in layers:
            if layer.unwrap is not None:
                unwrap = layer.unwrap
            if layer.wrap is not None:
                wrap = layer.wrap
        return ResolvedConfig(
            profile=profile,
            layers=tuple(layer.models for layer in layers),
            unwrap=unwrap,
            wrap=wrap,
        )

    def overrides_for(self, model: type) -> dict[str, FieldOverride]:
        """Field overrides for ``model`` from the base layer only."""
        return self.resolve().overrides_for(model)


@dataclass(frozen=True)
class ResolvedConfig:
    """A :class:`Config` with one profile (or none) selected."""

    profile: str | None
    layers: tuple[Mapping[str, ModelOverrides], ...]
    unwrap: JsonPath
    wrap: tuple[str, ...]

    def overrides_for(self, model: type) -> dict[str, FieldOverride]:
        """Merged field overrides for ``model``.

        Later layers override earlier ones key by key within each field, except
        that ``required`` and ``default`` are treated as one setting: a layer
        that sets either replaces both.
        """
        merged: dict[str, dict[str, Any]] = {}
        for layer in self.layers:
            for name, override in _lookup(layer, model).items():
                keys = override.set_keys()
                current = merged.setdefault(name, {})
                if "required" in keys or "default" in keys:
                    current.pop("required", None)
                    current.pop("default", None)
                current.update(keys)
        try:
            return {name: FieldOverride.model_validate(keys) for name, keys in merged.items()}
        except ValidationError as exc:
            where = f"profile {self.profile!r}" if self.profile else "base config"
            raise ConfigError(
                f"overrides for {model.__qualname__} conflict after applying {where}:\n{exc}"
            ) from exc


def _lookup(models: Mapping[str, ModelOverrides], model: type) -> Mapping[str, FieldOverride]:
    qualified = f"{model.__module__}.{model.__qualname__}"
    for key in (qualified, model.__qualname__, model.__name__):
        if key in models:
            return models[key].fields
    return {}


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


def _tool_table(data: dict[str, Any]) -> dict[str, Any] | None:
    tool = data.get("tool")
    if isinstance(tool, dict):
        table = tool.get("wireshape")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(table, dict):
            return table  # pyright: ignore[reportUnknownVariableType]
    return None


def load_config(path: str | os.PathLike[str]) -> Config:
    """Load a config file.

    A file named ``pyproject.toml`` is read from its ``[tool.wireshape]`` table;
    any other file is treated as a standalone wireshape config.
    """
    p = Path(path)
    data = _read_toml(p)
    if p.name == "pyproject.toml":
        data = _tool_table(data) or {}
    return Config.from_mapping(data, source=str(p))


def find_pyproject_config(start: str | os.PathLike[str] | None = None) -> Config | None:
    """Walk up from ``start`` (default: cwd) to the nearest ``pyproject.toml``.

    Returns its ``[tool.wireshape]`` config, or ``None`` when there is no
    pyproject or it has no such table.
    """
    here = Path(start) if start is not None else Path.cwd()
    for directory in (here, *here.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            table = _tool_table(_read_toml(candidate))
            return None if table is None else Config.from_mapping(table, source=str(candidate))
    return None
