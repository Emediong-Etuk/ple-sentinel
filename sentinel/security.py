"""Keeps credentials out of logs and refuses commands that could only wreck the task container."""

from __future__ import annotations

import os
import re

_KEY_NAME = re.compile(r"key|token|secret|password", re.I)
_KEY_SHAPE = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|AIza[\w-]{30,}|gh[pousr]_[A-Za-z0-9]{20,})")
# A guard against accidents, not a sandbox: the evaluator's container, which has no network, is the boundary.
_REFUSED = [
    (re.compile(r"\brm\s+(?:-\w+\s+)*-\w*[rR]\w*\s+(?:-\S+\s+)*(?:/|/\*|~|/app/?|/filesystem/?)(?:\s|;|&|$)"),
     "deleting a whole project root"),
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"), "a fork bomb"),
    (re.compile(r"\bmkfs(\.\w+)?\b|\bdd\b[^|;]*\bof=/dev/(?!null)"), "writing to a device"),
    (re.compile(r"\bkill\s+(?:-\w+\s+)*-1\b"), "killing every process"),
]


def redact(text: str) -> str:
  for name, value in os.environ.items():
    if _KEY_NAME.search(name) and len(value) >= 8:
      text = text.replace(value, f"[{name}]")
  return _KEY_SHAPE.sub("[redacted]", text)


def refusal(command: str) -> str | None:
  return next((why for pattern, why in _REFUSED if pattern.search(command)), None)
