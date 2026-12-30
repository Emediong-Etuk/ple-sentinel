"""Lists the project's files once and flags what looks like several revisions of one document."""

from __future__ import annotations

import posixpath
import re
import shlex

import taskbridge

SUPERSEDED = re.compile(r"supersed|obsolete|outdated|\bvoid\b|do[ _-]?not[ _-]?use|(^|[/_ -])old([/_ .-]|$)", re.I)
REVISION = re.compile(r"[ _.-]*(?:rev(?:ision)?[ _.-]*[a-z0-9]{1,3}|v\d{1,3}|supersed\w*|obsolete|final|draft|old)(?=[ _.-]|$)", re.I)


def stem(path: str) -> str:
  """The file name without its revision markers and extension."""
  base = posixpath.splitext(posixpath.basename(path))[0]
  return re.sub(r"[ _.-]+", " ", REVISION.sub("", base)).strip().lower()


def analyse(paths: list[str]) -> dict:
  """Groups files by document; it reports candidates and never picks the governing one."""
  groups: dict[str, list[str]] = {}
  for path in paths:
    groups.setdefault(stem(path), []).append(path)
  return {
      "superseded": [p for p in paths if SUPERSEDED.search(p)],
      "families": [g for g in groups.values()
                   if len(g) > 1 and any(REVISION.search(posixpath.basename(p)) for p in g)],
  }


async def survey(session) -> tuple[str, dict]:
  """Returns a digest for the prompt and the structured findings."""
  roots = [session.workdir]
  roots += [r for r in ("/filesystem", "/app/files") if r in session.instruction and not session.workdir.startswith(r)]
  command = ("find " + " ".join(shlex.quote(r) for r in dict.fromkeys(roots))
             + r" -type f -not -path '*/.*' -not -path '*/node_modules/*' -not -path '*/site-packages/*'"
             r" -printf '%s\t%p\n' 2>/dev/null | sort -t$'\t' -k2 | head -400")
  try:
    result = await session.exec(command, 60)
  except taskbridge.TaskError as exc:
    return f"(the file survey failed: {exc})", {}
  files = [line.split("\t", 1) for line in result["output"].splitlines() if "\t" in line]
  found = analyse([p for _, p in files])
  lines = [f"{size:>10}  {path}" for size, path in files[:250]]
  if len(files) > 250:
    lines.append(f"... {len(files) - 250} or more further files; list them with find")
  text = "Project files (bytes, path):\n" + ("\n".join(lines) or "(none found)")
  if found["superseded"]:
    text += "\n\nMarked as superseded by name (confirm in the documents):\n" + "\n".join(found["superseded"])
  if found["families"]:
    text += ("\n\nPossible revisions of one document (the documents decide which governs, not the file name):\n"
             + "\n".join(" | ".join(g) for g in found["families"][:30]))
  return text, {"files": len(files), **found}
