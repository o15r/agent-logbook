"""Adapters turn an agent's native transcript lines into the common model.

An adapter exposes `parse(lines, context) -> Parsed`. To support a new agent, add a module
here and register it in ADAPTERS.
"""
from . import claude_code, codex, opencode
from .base import Parsed

ADAPTERS = {
    "claude_code": claude_code,
    "codex": codex,
    "opencode": opencode,
}

__all__ = ["ADAPTERS", "Parsed"]
