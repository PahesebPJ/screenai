"""Toolbox assembly. Each module listed here exposes `tools(config) -> list[Tool]`.

Modules are optional: a missing one (or one whose dependencies are absent) is skipped, so the core works
before every tool exists and on machines without e.g. memoseb.
"""
from __future__ import annotations

import importlib
import logging

from ..config import Config
from .base import Tool

log = logging.getLogger(__name__)

TOOL_MODULES = (
    "screenai.tools.screen",
    "screenai.tools.web",
    "screenai.tools.apps",
    "screenai.tools.memory",
    "screenai.tools.reminders",
)


def build_toolbox(config: Config) -> dict[str, Tool]:
    box: dict[str, Tool] = {}
    for module_name in TOOL_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        try:
            for tool in module.tools(config):
                box[tool.name] = tool
        except Exception as e:  # noqa: BLE001 - a broken optional tool must not take the assistant down
            log.warning("tool module %s failed to load: %s", module_name, e)
    return box


def policy_for(config: Config, tool: Tool) -> str:
    policy = (config.get("actions") or {}).get(tool.name, tool.default_policy)
    return policy if policy in ("ask", "allow", "deny") else "ask"
