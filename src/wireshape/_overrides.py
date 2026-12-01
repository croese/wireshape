"""Apply TOML field overrides to pydantic models.

For each model class that has overrides (directly, or through a nested model
type in one of its fields) the :class:`Resolver` builds a *derived* subclass with
the affected fields redefined. Because the derived class subclasses the user's
model, ``isinstance(obj, User)`` keeps working and the static type is unchanged.
"""

from __future__ import annotations

import datetime as dt
import sys
import types
import typing
from collections.abc import Mapping
from typing import Annotated, Any, Union, cast, get_args, get_origin

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    BeforeValidator,
    Field,
    PlainSerializer,
    TypeAdapter,
    create_model,
    model_validator,
)
from pydantic.fields import FieldInfo

if sys.version_info >= (3, 13):
    from typing import TypeIs
else:  # pragma: no cover
    from typing_extensions import TypeIs

from ._config import CONSTRAINT_KEYS, FieldOverride, ResolvedConfig
from .errors import ConfigError

__all__ = ["Resolver"]

_DATE_TYPES: tuple[type, ...] = (dt.datetime, dt.date, dt.time)


class Resolver:
    """Maps user types to their override-applied equivalents, with caching."""

    def __init__(self, config: ResolvedConfig) -> None:
        self.config = config
        self._models: dict[type[BaseModel], type[BaseModel]] = {}
        self._building: set[type[BaseModel]] = set()
        self._adapters: dict[Any, TypeAdapter[Any]] = {}

    # -- public API -------------------------------------------------------

    def model(self, cls: type[BaseModel]) -> type[BaseModel]:
        """Return the derived model for ``cls`` (or ``cls`` itself if unaffected)."""
        if cls in self._models:
            return self._models[cls]
        if cls in self._building:
            # Self-referencing model: the inner reference keeps the original
            # class. Overrides still apply at the outermost level.
            return cls
        self._building.add(cls)
        try:
            derived = self._build(cls)
        finally:
            self._building.discard(cls)
        self._models[cls] = derived
        self._models[derived] = derived
        return derived

    def type(self, tp: Any) -> Any:
        """Rewrite a type expression, swapping models for their derived versions."""
        if _is_model_class(tp):
            return self.model(tp)
        origin = get_origin(tp)
        args = get_args(tp)
        if origin is None or not args:
            return tp
        new_args = tuple(self.type(a) for a in args)
        if all(n is o for n, o in zip(new_args, args, strict=True)):
            return tp
        if origin is Annotated:
            return Annotated[new_args[0], *args[1:]]  # pyright: ignore[reportInvalidTypeArguments]
        if origin in (Union, types.UnionType):
            return Union[new_args]  # noqa: UP007
        try:
            return origin[new_args]
        except TypeError:
            return tp

    def adapter(self, tp: Any) -> TypeAdapter[Any]:
        """A cached ``TypeAdapter`` for the rewritten form of ``tp``."""
        try:
            return self._adapters[tp]
        except KeyError:
            adapter = TypeAdapter[Any](self.type(tp))
            self._adapters[tp] = adapter
            return adapter
        except TypeError:  # unhashable type expression
            return TypeAdapter[Any](self.type(tp))

    def convert(self, value: Any) -> Any:
        """Re-home model instances (recursively) onto their derived classes.

        Used before serializing request bodies so that send-side overrides
        (aliases, excludes, formats) apply to objects built from the user's
        original classes. No validation is run.
        """
        if isinstance(value, BaseModel):
            cls = type(value)
            derived = self.model(cls)
            names = type(value).model_fields
            values = {name: self.convert(getattr(value, name)) for name in names}
            if derived is cls and all(values[n] is getattr(value, n) for n in names):
                return value
            extra = value.__pydantic_extra__ or {}
            return derived.model_construct(
                _fields_set=set(value.model_fields_set), **values, **extra
            )
        if isinstance(value, list | tuple | set | frozenset):
            items = cast("typing.Collection[Any]", value)
            container = type(items)
            return container(self.convert(v) for v in items)  # pyright: ignore[reportCallIssue]
        if isinstance(value, dict):
            mapping = cast("dict[Any, Any]", value)
            return {k: self.convert(v) for k, v in mapping.items()}
        return value

    # -- building ---------------------------------------------------------

    def _build(self, cls: type[BaseModel]) -> type[BaseModel]:
        overrides = self.config.overrides_for(cls)
        unknown = sorted(set(overrides) - set(cls.model_fields))
        if unknown:
            raise ConfigError(
                f"config for model {_name(cls)} references unknown field(s): " + ", ".join(unknown)
            )

        definitions: dict[str, Any] = {}
        strip_keys: set[str] = set()
        for name, info in cls.model_fields.items():
            annotation = self.type(info.annotation)
            override = overrides.get(name)
            if override is None:
                if annotation is not info.annotation:
                    definitions[name] = Annotated[annotation, info]
                continue
            definitions[name] = self._field(cls, name, info, annotation, override)
            if override.exclude in ("receive", "both"):
                strip_keys |= _input_keys(name, info, override)

        if not definitions:
            return cls

        validators: dict[str, Any] = {}
        if strip_keys:
            frozen_keys = frozenset(strip_keys)

            def _drop_received(data: Any) -> Any:
                if isinstance(data, dict):
                    mapping = cast("dict[Any, Any]", data)
                    return {k: v for k, v in mapping.items() if k not in frozen_keys}
                return data

            validators["_wireshape_drop_received"] = model_validator(mode="before")(_drop_received)

        derived = create_model(
            cls.__name__,
            __base__=cls,
            __module__=cls.__module__,
            __doc__=cls.__doc__,
            __validators__=validators,
            **definitions,
        )
        # Instances of the derived class must compare equal to instances of the
        # user's class with the same values; pydantic's __eq__ demands the exact
        # same class. Python tries a subclass's __eq__ first, so this also
        # covers ``original == derived``.
        setattr(derived, _ORIGIN_ATTR, original_class(cls))
        setattr(derived, "__eq__", _derived_eq)  # noqa: B010
        return derived

    def _field(
        self,
        cls: type[BaseModel],
        name: str,
        info: FieldInfo,
        annotation: Any,
        override: FieldOverride,
    ) -> Any:
        where = f"{_name(cls)}.{name}"
        field_kwargs: dict[str, Any] = {}

        if override.alias is not None:
            field_kwargs.update(
                alias=override.alias,
                validation_alias=override.alias,
                serialization_alias=override.alias,
            )
        for key in ("path", "aliases"):
            if getattr(override, key) is not None and override.exclude in ("receive", "both"):
                raise ConfigError(f"{where}: {key!r} cannot be combined with exclude = 'receive'")
        if override.path is not None:
            field_kwargs["validation_alias"] = _alias_path(override.path)
        if override.aliases is not None:
            primary = _receive_choices(name, info, field_kwargs.get("validation_alias"))
            extra = [a if isinstance(a, str) else _alias_path(a) for a in override.aliases]
            field_kwargs["validation_alias"] = AliasChoices(*primary, *extra)
        for key in CONSTRAINT_KEYS:
            value = getattr(override, key)
            if value is not None:
                field_kwargs[key] = value
        if override.exclude in ("send", "both"):
            field_kwargs["exclude"] = True

        # The field is rebuilt from the code-declared attributes minus any
        # default, then the (possibly overridden) default is set explicitly.
        if override.has_default:
            field_kwargs.update(default=override.default, validate_default=True)
        elif override.required is True:
            pass
        elif override.required is False and info.is_required():
            field_kwargs["default"] = None
            annotation = Union[annotation, None]  # noqa: UP007
        elif info.default_factory is not None:
            field_kwargs["default_factory"] = info.default_factory
        elif not info.is_required():
            field_kwargs["default"] = info.default

        if override.format is not None:
            annotation = _with_format(annotation, override.format, where)

        required = "default" not in field_kwargs and "default_factory" not in field_kwargs
        if override.exclude in ("receive", "both") and required:
            raise ConfigError(
                f"{where}: exclude = {override.exclude!r} needs a default "
                "(set 'default' or 'required = false')"
            )

        spec = info.asdict()
        return Annotated[  # pyright: ignore[reportCallIssue]
            annotation,
            *spec["metadata"],
            Field(**_code_attributes(spec["attributes"])),
            Field(**field_kwargs),
        ]


#: FieldInfo attributes that are not ``Field()`` arguments or that we set ourselves.
_SKIPPED_ATTRIBUTES = frozenset({"default", "default_factory", "alias_priority"})


def _code_attributes(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """The code-declared ``Field()`` arguments, minus defaults."""
    return {
        k: v
        for k, v in attributes.items()
        if k not in _SKIPPED_ATTRIBUTES and v is not None and not (k == "repr" and v is True)
    }


_ORIGIN_ATTR = "__wireshape_origin__"


def original_class(cls: type[BaseModel]) -> type[BaseModel]:
    """The user's class behind a (possibly derived) model class."""
    origin: type[BaseModel] = getattr(cls, _ORIGIN_ATTR, cls)
    return origin


def _derived_eq(self: BaseModel, other: object) -> bool:
    if not isinstance(other, BaseModel):
        return NotImplemented
    if original_class(type(self)) is not original_class(type(other)):
        return False
    return (
        self.__pydantic_private__ == other.__pydantic_private__
        and (self.__pydantic_extra__ or {}) == (other.__pydantic_extra__ or {})
        and all(
            getattr(self, name) == getattr(other, name)
            for name in original_class(type(self)).model_fields
        )
    )


def _is_model_class(tp: object) -> TypeIs[type[BaseModel]]:
    return isinstance(tp, type) and issubclass(tp, BaseModel)


def _alias_path(path: tuple[str | int, ...]) -> AliasPath:
    first, *rest = path
    assert isinstance(first, str)  # guaranteed by FieldOverride validation
    return AliasPath(first, *rest)


def _receive_choices(
    name: str, info: FieldInfo, override: str | AliasPath | None
) -> list[str | AliasPath]:
    """The key(s) a field is normally read from, before any extra ``aliases``."""
    current = override if override is not None else info.validation_alias or info.alias or name
    if isinstance(current, AliasChoices):
        return list(current.choices)
    return [current]


def _name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _input_keys(name: str, info: FieldInfo, override: FieldOverride) -> set[str]:
    keys = {name}
    for alias in (override.alias, info.alias, info.validation_alias):
        if isinstance(alias, str):
            keys.add(alias)
    return keys


def _strip_optional(annotation: Any) -> Any:
    if get_origin(annotation) in (Union, types.UnionType):
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return annotation


def _with_format(annotation: Any, fmt: str, where: str) -> Any:
    base = _strip_optional(annotation)
    if base not in _DATE_TYPES:
        raise ConfigError(f"{where}: 'format' only applies to date, datetime or time fields")

    def parse(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        parsed = dt.datetime.strptime(value, fmt)
        if base is dt.date:
            return parsed.date()
        if base is dt.time:
            return parsed.time()
        return parsed

    def render(value: dt.date | dt.time) -> str:
        return value.strftime(fmt)

    return Annotated[
        annotation,
        BeforeValidator(parse),
        PlainSerializer(render, return_type=str, when_used="unless-none"),
    ]
