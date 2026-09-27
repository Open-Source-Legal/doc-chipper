"""What to run for one document: :class:`PipelineOptions`.

Front ends build options from an untrusted request with
:meth:`PipelineOptions.from_dict`. Only request fields come from the request;
routing tables and ``allow_class_paths`` are trusted keyword arguments the
front end supplies, so a caller can never widen what may be loaded.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from gremlins.constants import DEFAULT_PARSERS, DEFAULT_THUMBNAILERS

# Values for ``PipelineOptions.images``.
IMAGES_INLINE = "inline"
IMAGES_SEPARATE = "separate"
IMAGE_MODES = (IMAGES_INLINE, IMAGES_SEPARATE)


class InvalidOptions(ValueError):
    """A request's options are malformed."""


@dataclass
class PipelineOptions:
    """What to run for one document.

    Attributes:
        parser: Registered parser name; None routes by file type.
        converter: Registered converter name, or None for no conversion.
        enrichers: Ordered enricher chain.
        thumbnail: Whether to render a thumbnail.
        thumbnailer: Registered thumbnailer name; None routes by file type.
        settings: Per-component settings overrides keyed by component name.
        parser_kwargs: Call-time kwargs passed to ``parse_document``.
        default_parsers / default_thumbnailers: File-type routing tables.
        allow_class_paths: Whether names may be dotted class paths (library
            use). The HTTP service and the extractor set this False.
    """

    parser: Optional[str] = None
    converter: Optional[str] = None
    enrichers: list[str] = field(default_factory=list)
    thumbnail: bool = False
    thumbnailer: Optional[str] = None
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    parser_kwargs: dict[str, Any] = field(default_factory=dict)
    default_parsers: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_PARSERS))
    default_thumbnailers: Mapping[str, str] = field(
        default_factory=lambda: dict(DEFAULT_THUMBNAILERS)
    )
    allow_class_paths: bool = True

    @classmethod
    def from_dict(
        cls,
        data: Optional[Mapping[str, Any]],
        *,
        default_converter: Optional[str] = None,
        default_parsers: Optional[Mapping[str, str]] = None,
        default_thumbnailers: Optional[Mapping[str, str]] = None,
        allow_class_paths: bool = False,
    ) -> PipelineOptions:
        """Build options from a request's ``options`` object.

        Args:
            data: The request fields (see :data:`REQUEST_FIELDS`). ``None``
                means all defaults.
            default_converter: Converter to apply when the request names none.
            default_parsers / default_thumbnailers: Routing tables (default:
                the built-in tables).
            allow_class_paths: Trusted; never read from ``data``.

        Raises:
            InvalidOptions: On unknown fields or wrongly typed values.
        """
        data = dict(data or {})
        unknown = sorted(set(data) - set(REQUEST_FIELDS))
        if unknown:
            raise InvalidOptions(f"Unknown option(s): {', '.join(unknown)}")
        for name, value in data.items():
            if value is None and name in _NULLABLE:
                continue
            expected = REQUEST_FIELDS[name]
            if not _matches(value, expected):
                raise InvalidOptions(f"Option '{name}' must be {_TYPE_NAMES[expected]}")
        enrichers = data.get("enrichers") or []
        if not all(isinstance(e, str) for e in enrichers):
            raise InvalidOptions("Option 'enrichers' must be a list of strings")
        settings = data.get("settings") or {}
        for component, values in settings.items():
            if not isinstance(values, dict):
                raise InvalidOptions(f"Settings for '{component}' must be an object")
        kwargs: dict[str, Any] = {}
        if default_parsers is not None:
            kwargs["default_parsers"] = dict(default_parsers)
        if default_thumbnailers is not None:
            kwargs["default_thumbnailers"] = dict(default_thumbnailers)
        return cls(
            parser=data.get("parser"),
            converter=data.get("converter") or default_converter,
            enrichers=list(enrichers),
            thumbnail=bool(data.get("thumbnail", False)),
            thumbnailer=data.get("thumbnailer"),
            settings={k: dict(v) for k, v in settings.items()},
            parser_kwargs=dict(data.get("parser_kwargs") or {}),
            allow_class_paths=allow_class_paths,
            **kwargs,
        )


# Request field -> expected JSON type.
REQUEST_FIELDS: dict[str, type] = {
    "parser": str,
    "converter": str,
    "enrichers": list,
    "thumbnail": bool,
    "thumbnailer": str,
    "settings": dict,
    "parser_kwargs": dict,
}
_NULLABLE = frozenset({"parser", "converter", "thumbnailer", "settings", "parser_kwargs"})
_TYPE_NAMES = {str: "a string", list: "a list", bool: "a boolean", dict: "an object"}


def _matches(value: Any, expected: type) -> bool:
    if expected is bool:
        return isinstance(value, bool)
    return isinstance(value, expected)
