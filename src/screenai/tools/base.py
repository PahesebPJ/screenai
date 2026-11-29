"""Tool contract shared by every tool module.

A tool module exposes `def tools(config: Config) -> list[Tool]` (return [] when unavailable). Tools never
run shell strings; each one validates its own arguments and returns a ToolOutput. Policy (ask/allow/deny)
lives in config `[actions].<tool name>` and is enforced by the agent, not by the tool.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..config import Config
from ..providers.base import Media, ToolSpec


@dataclass
class ToolOutput:
    text: str
    images: list[Media] = field(default_factory=list)
    is_error: bool = False


class ToolArgumentError(ValueError):
    """Raised by a tool when the model passed invalid arguments; message goes back to the model."""


@dataclass
class ToolContext:
    config: Config
    notify: Callable[[str], None] = lambda _msg: None  # short status line for the UI


@dataclass
class Tool:
    spec: ToolSpec
    run: Callable[[dict[str, Any], ToolContext], ToolOutput]
    describe: Callable[[dict[str, Any]], str]  # exact, human-readable description shown in confirmations
    default_policy: str = "ask"

    @property
    def name(self) -> str:
        return self.spec.name


class Confirmer(Protocol):
    def confirm(self, title: str, detail: str) -> bool:
        """Ask the user to approve an action. Must return False on timeout/close/error."""
        ...


class DenyAll:
    def confirm(self, title: str, detail: str) -> bool:
        return False


class AllowAll:
    """Only for tests and explicit `--yes` usage."""

    def confirm(self, title: str, detail: str) -> bool:
        return True


def require_str(args: dict[str, Any], key: str, *, max_len: int = 500, optional: bool = False) -> str:
    value = args.get(key)
    if value is None or value == "":
        if optional:
            return ""
        raise ToolArgumentError(f"falta el argumento '{key}'")
    if not isinstance(value, str):
        raise ToolArgumentError(f"'{key}' debe ser texto")
    value = value.strip()
    if len(value) > max_len:
        raise ToolArgumentError(f"'{key}' es demasiado largo (máx. {max_len})")
    return value
