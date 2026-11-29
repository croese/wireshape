"""Loading and validating the TOML field-override configuration."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from .errors import ConfigError

__all__ = ["Config", "FieldOverride", "ModelOverrides", "find_pyproject_config", "load_config"]

#: Constraint keys that map 1:1 onto ``pydantic.Field`` keyword arguments.
CONSTRAINT_KEYS = ("gt", "ge", "lt", "le", "multiple_of", "min_length", "max_length", "pattern")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FieldOverride(_Strict):
    """Overrides for a single model field.

    Only keys that are present in the TOML take effect; everything else keeps the
    behaviour declared in code.
    """

    alias: str | None = None
    """JSON key used both when sending and receiving."""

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
        return self


class ModelOverrides(_Strict):
    """Overrides for one model, keyed by Python field name."""

    fields: dict[str, FieldOverride] = {}


class Config(_Strict):
    """Parsed trequests configuration.

    ``models`` is keyed by fully qualified class name (``"myapp.models.User"``),
    by qualified name (``"Outer.User"``) or by bare class name (``"User"``).
    The most specific matching entry wins; entries are not merged.
    """

    models: dict[str, ModelOverrides] = {}

    @classmethod
    def from_mapping(cls, data: dict[str, Any], *, source: str = "<mapping>") -> Config:
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ConfigError(f"invalid trequests config in {source}:\n{exc}") from exc

    def overrides_for(self, model: type) -> dict[str, FieldOverride]:
        qualified = f"{model.__module__}.{model.__qualname__}"
        for key in (qualified, model.__qualname__, model.__name__):
            if key in self.models:
                return dict(self.models[key].fields)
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
        table = tool.get("trequests")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(table, dict):
            return table  # pyright: ignore[reportUnknownVariableType]
    return None


def load_config(path: str | os.PathLike[str]) -> Config:
    """Load a config file.

    A file named ``pyproject.toml`` is read from its ``[tool.trequests]`` table;
    any other file is treated as a standalone trequests config.
    """
    p = Path(path)
    data = _read_toml(p)
    if p.name == "pyproject.toml":
        data = _tool_table(data) or {}
    return Config.from_mapping(data, source=str(p))


def find_pyproject_config(start: str | os.PathLike[str] | None = None) -> Config | None:
    """Walk up from ``start`` (default: cwd) to the nearest ``pyproject.toml``.

    Returns its ``[tool.trequests]`` config, or ``None`` when there is no
    pyproject or it has no such table.
    """
    here = Path(start) if start is not None else Path.cwd()
    for directory in (here, *here.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            table = _tool_table(_read_toml(candidate))
            return None if table is None else Config.from_mapping(table, source=str(candidate))
    return None
