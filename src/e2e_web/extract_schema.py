"""Python-type and JSON-Schema compilation for ``Agent.extract()``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from inspect import cleandoc, signature
import json
from typing import Any, get_origin

from jsonschema import Draft202012Validator, SchemaError, ValidationError as JsonSchemaValidationError
from pydantic import BaseModel, TypeAdapter, ValidationError as PydanticValidationError
from pydantic._internal._config import ConfigWrapper
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import SchemaValidator, core_schema

from .agent_support import schema_shape
from .errors import E2EError

_MAX_ISSUE_CHARS = 300
_CAN_DISABLE_PREBUILT = "_use_prebuilt" in signature(SchemaValidator).parameters


class ExtractValidationError(ValueError):
    """Raised when an extracted value fails schema validation."""

    def __init__(self, issue: str, *, required_fields: tuple[str, ...] = ()) -> None:
        super().__init__(issue)
        self.issue = issue[:_MAX_ISSUE_CHARS]
        self.required_fields = required_fields


@dataclass(frozen=True)
class CompiledExtractSchema:
    """Compiled extraction specification decoupling Python validation from wire JSON Schema."""

    wire_schema: dict[str, Any] | bool
    allows_none: Callable[[], bool]
    required_fields: tuple[str, ...]
    validate: Callable[[Any], Any]


class _ExtractJsonSchema(GenerateJsonSchema):
    def dataclass_schema(self, schema: core_schema.DataclassSchema) -> JsonSchemaValue:
        document = super().dataclass_schema(schema)
        cls = schema["cls"]
        if "description" not in document and cls.__doc__:
            # Older Pydantic versions also drop user-written stdlib dataclass docstrings.
            generated = f"{cls.__name__}{signature(cls)}".replace(" -> None", "")
            if cls.__doc__ != generated:
                document["description"] = cleandoc(cls.__doc__)
        return document


def _top_required_fields(document: Any) -> tuple[str, ...]:
    if not isinstance(document, dict):
        return ()
    required = document.get("required")
    if isinstance(required, list) and all(isinstance(item, str) for item in required):
        return tuple(required)
    return ()


def _format_pydantic_loc(loc: tuple[Any, ...]) -> str:
    parts: list[str] = []
    for segment in loc:
        if isinstance(segment, int):
            parts.append(f"[{segment}]")
        elif parts:
            parts.append(f".{segment}")
        else:
            parts.append(str(segment))
    return "".join(parts)


def _format_pydantic_errors(exc: PydanticValidationError) -> str:
    items: list[str] = []
    for error in exc.errors()[:5]:
        path = _format_pydantic_loc(tuple(error.get("loc") or ()))
        msg = str(error.get("msg") or "invalid value")
        items.append(f"{path}: {msg}" if path else msg)
    return "; ".join(items)[:_MAX_ISSUE_CHARS] or "schema validation failed"


_CORE_CHILDREN = (
    "schema", "items_schema", "keys_schema", "values_schema", "extras_schema", "extras_keys_schema",
    "json_schema", "python_schema", "lax_schema", "strict_schema", "definitions", "steps",
)


def _configure_core_schema(schema: dict[str, Any], *, strict: bool) -> tuple[dict[str, Any], bool, bool]:
    """Set defaults at config boundaries and detect explicit JSON Schema rules."""
    custom_json_schema = False
    has_lax_override = False

    def configure(node: Any) -> Any:
        nonlocal custom_json_schema, has_lax_override
        if isinstance(node, list):
            return [configure(item) for item in node]
        if isinstance(node, tuple):
            # Union branches can carry a diagnostic label.
            return (configure(node[0]), *node[1:]) if node else node
        if not isinstance(node, dict):
            return node

        updated = dict(node)
        has_lax_override |= node.get("strict") is False
        if node["type"] in {"model", "dataclass", "typed-dict"}:
            config = node.get("config") or {}
            has_lax_override |= config.get("strict") is False
            updated["config"] = {"strict": strict, **config}
            cls = node.get("cls")
            cls_config = getattr(cls, "model_config", None) or getattr(cls, "__pydantic_config__", None) or {}
            custom_json_schema |= bool(cls_config.get("json_schema_extra"))
        metadata = node.get("metadata") or {}
        custom_json_schema |= bool(
            metadata.get("pydantic_js_extra") or metadata.get("pydantic_js_annotation_functions")
        )
        for key in _CORE_CHILDREN:
            if key in node:
                updated[key] = configure(node[key])
        for key in ("fields", "choices"):
            children = node.get(key)
            if isinstance(children, dict):
                updated[key] = {name: configure(child) for name, child in children.items()}
            elif isinstance(children, list):
                updated[key] = configure(children)
        return updated

    configured = configure(schema)
    return configured, custom_json_schema, has_lax_override


def _is_duck_typed_model(schema: Any) -> bool:
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return False
    return callable(getattr(schema, "model_json_schema", None)) and callable(getattr(schema, "model_validate", None))


def _is_supported_python_type(schema: Any) -> bool:
    return (
        schema is Any
        or isinstance(schema, (type, TypeAdapter))
        or get_origin(schema) is not None
        or hasattr(schema, "__supertype__")
    )


def _json_validator(document: dict[str, Any] | bool) -> Draft202012Validator:
    try:
        Draft202012Validator.check_schema(document)
    except SchemaError as exc:
        raise E2EError("INVALID_ARGUMENT", f"invalid extraction JSON schema: {exc.message}") from None
    return Draft202012Validator(document)


def _validate_json_schema(validator: Draft202012Validator, value: Any, required: tuple[str, ...]) -> None:
    try:
        validator.validate(value)
    except JsonSchemaValidationError as exc:
        raise ExtractValidationError(
            exc.message, required_fields=_top_required_fields(exc.schema) or required,
        ) from None


def _compile_json_schema(
    schema: Mapping[str, Any] | bool, *, post_validate: Callable[[Any], Any] | None = None,
) -> CompiledExtractSchema:
    document = dict(schema) if isinstance(schema, Mapping) else schema
    validator = _json_validator(document)
    required = _top_required_fields(document)

    def validate(value: Any) -> Any:
        _validate_json_schema(validator, value, required)
        try:
            return post_validate(value) if post_validate is not None else value
        except ValueError as exc:
            raise ExtractValidationError(str(exc), required_fields=required) from None

    return CompiledExtractSchema(
        wire_schema=schema_shape(document),
        allows_none=lambda: validator.is_valid(None),
        required_fields=required,
        validate=validate,
    )


def _compile_type_adapter(adapter: TypeAdapter[Any]) -> CompiledExtractSchema:
    try:
        document = adapter.json_schema(schema_generator=_ExtractJsonSchema)
        config = dict(adapter._config or {})
        if config.get("strict") is None:
            config["strict"] = True
        core_config = ConfigWrapper(config).core_config(None)
        core_schema, custom_json_schema, has_lax_override = _configure_core_schema(
            adapter.core_schema, strict=config["strict"],
        )
        custom_json_schema |= bool(config.get("json_schema_extra"))
        build_options = {"_use_prebuilt": False} if _CAN_DISABLE_PREBUILT else {}
        typed_validator = SchemaValidator(core_schema, config=core_config, **build_options)
    except Exception as exc:
        raise E2EError("INVALID_ARGUMENT", f"cannot build extraction schema: {exc}") from None
    validator = _json_validator(document)
    required = _top_required_fields(document)
    # Older cores reuse class validators in nested schemas. Keep their strict
    # default when there is no explicit coercion policy to preserve.
    force_strict = True if not _CAN_DISABLE_PREBUILT and config["strict"] and not has_lax_override else None

    def validate(value: Any) -> Any:
        try:
            raw_json = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ExtractValidationError(f"value is not valid JSON: {exc}", required_fields=required) from None
        if custom_json_schema:
            _validate_json_schema(validator, value, required)
        try:
            return typed_validator.validate_json(raw_json, strict=force_strict)
        except PydanticValidationError as exc:
            raise ExtractValidationError(_format_pydantic_errors(exc), required_fields=required) from None

    return CompiledExtractSchema(
        wire_schema=schema_shape(document),
        allows_none=lambda: validator.is_valid(None),
        required_fields=required,
        validate=validate,
    )


def _compile_python_type(schema: Any) -> CompiledExtractSchema:
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(schema)
    except Exception as exc:
        raise E2EError("INVALID_ARGUMENT", f"unsupported extraction type {schema!r}: {exc}") from None
    return _compile_type_adapter(adapter)


_compile_cached_python_type = lru_cache(maxsize=128)(_compile_python_type)


def compile_extract_schema(schema: Any = None) -> CompiledExtractSchema:
    """Compile a Python type, ``TypeAdapter``, or JSON Schema for ``Agent.extract()``."""
    if schema is None:
        return _compile_cached_python_type(str)
    if isinstance(schema, (Mapping, bool)):
        return _compile_json_schema(schema)
    if isinstance(schema, TypeAdapter):
        return _compile_type_adapter(schema)
    if _is_duck_typed_model(schema):
        try:
            document = schema.model_json_schema()
        except Exception as exc:
            raise E2EError("INVALID_ARGUMENT", f"invalid extraction schema model: {exc}") from None
        if not isinstance(document, Mapping):
            raise E2EError("INVALID_ARGUMENT", "model_json_schema() must return a mapping")
        return _compile_json_schema(document, post_validate=schema.model_validate)
    if not _is_supported_python_type(schema):
        raise E2EError(
            "INVALID_ARGUMENT",
            "extract schema must be a Python type annotation, Pydantic TypeAdapter, or JSON Schema",
        )
    try:
        hash(schema)
    except TypeError:
        return _compile_python_type(schema)
    return _compile_cached_python_type(schema)
