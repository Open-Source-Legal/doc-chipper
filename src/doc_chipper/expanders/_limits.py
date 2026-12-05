"""Shared fan-out and size limits for expanders."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from doc_chipper.core.settings_schema import PipelineSetting, SettingType

DEFAULT_MAX_CHILDREN = 1000
DEFAULT_MAX_TOTAL_BYTES = 256 * 1024 * 1024


def max_children_field(env_var: str):
    return field(
        default=DEFAULT_MAX_CHILDREN,
        metadata={
            "pipeline_setting": PipelineSetting(
                setting_type=SettingType.OPTIONAL,
                description="Most children returned; further members are skipped and reported",
                env_var=env_var,
            )
        },
    )


def max_total_bytes_field(env_var: str):
    return field(
        default=DEFAULT_MAX_TOTAL_BYTES,
        metadata={
            "pipeline_setting": PipelineSetting(
                setting_type=SettingType.OPTIONAL,
                description="Most bytes extracted across all children (decompression-bomb guard)",
                env_var=env_var,
            )
        },
    )


@dataclass
class Budget:
    """Counts children and bytes against the limits."""

    max_children: int
    max_total_bytes: int
    children: int = 0
    total_bytes: int = 0
    skipped: list[str] = field(default_factory=list)

    @classmethod
    def from_settings(cls, settings: Any, kwargs: dict[str, Any]) -> Budget:
        """Limits from call-time kwargs, else the component's resolved Settings."""
        return cls(
            max_children=int(kwargs.get("max_children", settings.max_children)),
            max_total_bytes=int(kwargs.get("max_total_bytes", settings.max_total_bytes)),
        )

    def remaining_bytes(self) -> int:
        return max(self.max_total_bytes - self.total_bytes, 0)

    def admit(self, name: str, size: int) -> bool:
        if self.children >= self.max_children:
            self.skipped.append(f"{name}: over the {self.max_children}-child limit")
            return False
        if size > self.remaining_bytes():
            self.skipped.append(f"{name}: over the {self.max_total_bytes}-byte limit")
            return False
        self.children += 1
        self.total_bytes += size
        return True
