"""Evidence, requirements, conflicts, checks and deliverables of one task, and the deterministic safety gate.

The model proposes entries. Only code in this module (and the readers it calls) sets a status, and there is no tool
that lets the model set one.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from sentinel import calc
from sentinel import documents
from sentinel import formulas

VERIFIED, FAILED, CONFLICTING = "verified", "failed", "conflicting"
MISSING, UNABLE = "missing evidence", "unable to verify"
MAX_ENTRIES = 600


class LedgerError(ValueError):
  """A proposed entry that is incomplete or refers to something unknown."""


@dataclasses.dataclass
class Issue:
  critical: bool
  kind: str  # the failure class shown in reports
  ref: str
  text: str

  @property
  def key(self) -> str:
    return f"{self.kind}:{self.ref}:{self.text}"


def _text(item: dict, key: str, required: bool = True) -> str:
  value = str(item.get(key) or "").strip()
  if required and not value:
    raise LedgerError(f"{key} is required")
  return value[:2000]


class Ledger:

  def __init__(self, read):
    """`read(path)` is an async function returning the bytes of a file in the task container."""
    self.read = read
    self.evidence: dict[str, dict] = {}
    self.requirements: dict[str, dict] = {}
    self.conflicts: dict[str, dict] = {}
    self.checks: dict[str, dict] = {}
    self.deliverables: dict[str, dict] = {}
    self.history: list[dict] = []
    self.repairs: list[dict] = []
    self._segments: dict[tuple, list] = {}

  # ---- reading files

  async def load(self, path: str) -> tuple[str, bytes]:
    """Reads `path`, or `archive.zip!member`."""
    outer, _, inner = path.partition("!")
    data = await self.read(outer)
    return (inner, documents.member(data, inner)) if inner else (outer, data)

  async def segments(self, path: str) -> list[tuple[str, str]]:
    name, data = await self.load(path)
    key = (path, len(data), hash(data))
    if key not in self._segments:
      self._segments[key] = documents.segments(name, data)
    return self._segments[key]

  # ---- entries

  def _room(self, book: dict) -> None:
    if len(book) >= MAX_ENTRIES:
      raise LedgerError(f"the ledger holds {MAX_ENTRIES} entries already; record only what decides something")

  async def add_evidence(self, item: dict) -> dict:
    self._room(self.evidence)
    entry = {
        "id": f"EV-{len(self.evidence) + 1:03d}", "claim": _text(item, "claim"), "value": item.get("value"),
        "unit": _text(item, "unit", False), "source": _text(item, "source"), "quote": _text(item, "quote"),
        "revision": _text(item, "revision", False) or "not stated",
        "basis": "inferred" if item.get("basis") == "inferred" else "stated",
    }
    try:
      where = documents.find_quote(await self.segments(entry["source"]), entry["quote"])
      entry["location"] = where or ""
      entry["status"] = VERIFIED if where else FAILED
      entry["note"] = "" if where else "the quoted text is not in the source"
      if where and entry["basis"] == "stated" and isinstance(entry["value"], (int, float)) \
          and not isinstance(entry["value"], bool) and not _states(entry["quote"], entry["value"]):
        entry["status"], entry["note"] = FAILED, "the quote does not contain the value; quote it, or mark it inferred"
    except documents.Unreadable as exc:
      entry.update(location="", status=UNABLE, note=str(exc))
    except Exception as exc:  # the container could not read it: no such file, permission, size
      entry.update(location="", status=MISSING, note=str(exc)[:300])
    self.evidence[entry["id"]] = entry
    return entry

  def add_requirement(self, item: dict) -> dict:
    self._room(self.requirements)
    for ref in item.get("evidence_ids") or []:
      if ref not in self.evidence:
        raise LedgerError(f"no evidence {ref}")
    kind = str(item.get("kind", "")).lower()
    if kind not in ("hard", "soft"):
      raise LedgerError("kind is hard (safety, code or feasibility) or soft")
    entry = {
        "id": f"RQ-{len(self.requirements) + 1:03d}", "description": _text(item, "description"),
        "source": _text(item, "source"), "clause": _text(item, "clause", False), "hard": kind == "hard",
        "discipline": _text(item, "discipline", False), "limit": item.get("limit"),
        "unit": _text(item, "unit", False), "evidence_ids": list(item.get("evidence_ids") or []), "withdrawn": "",
    }
    self.requirements[entry["id"]] = entry
    return entry

  def withdraw(self, ref: str, reason: str) -> dict:
    """Marks a requirement as not applying. It stays in the report and the outcome cannot be VERIFIED."""
    if ref not in self.requirements:
      raise LedgerError(f"no requirement {ref}")
    self.requirements[ref]["withdrawn"] = _text({"reason": reason}, "reason")
    return self.requirements[ref]

  def add_conflict(self, item: dict) -> dict:
    refs = list(item.get("evidence_ids") or [])
    unknown = [r for r in refs if r not in self.evidence]
    if len(refs) < 2 or unknown:
      raise LedgerError(f"a conflict names at least two recorded evidence ids{f'; unknown: {unknown}' if unknown else ''}")
    governing, rule = item.get("governing_id") or "", item.get("rule_evidence_id") or ""
    if governing and governing not in refs:
      raise LedgerError("governing_id is one of evidence_ids")
    if rule and rule not in self.evidence:
      raise LedgerError(f"no evidence {rule}")
    subject = _text(item, "subject")
    entry = next((c for c in self.conflicts.values() if c["subject"] == subject), None)
    if entry is None:
      entry = {"id": f"CF-{len(self.conflicts) + 1:03d}", "subject": subject}
      self.conflicts[entry["id"]] = entry
    # A conflict is settled only by a rule quoted from the documents, never by the newest file name alone.
    settled = bool(governing and rule and self.evidence[rule]["status"] in (VERIFIED, UNABLE))
    entry.update(evidence_ids=refs, governing_id=governing, rule_evidence_id=rule,
                 reason=_text(item, "reason", False), status=VERIFIED if settled else CONFLICTING)
    return entry

  def declare(self, item: dict) -> dict:
    path = _text(item, "path")
    entry = {"path": path, "members": [str(m) for m in item.get("members") or []]}
    self.deliverables[path] = entry
    return entry

  # ---- checks

  def _store(self, entry: dict) -> dict:
    """Keeps the newest result per check name; earlier ones stay in the history."""
    old = self.checks.get(entry["name"])
    if old:
      if old["requirement_id"] != entry["requirement_id"]:
        raise LedgerError(f"check {entry['name']!r} already belongs to {old['requirement_id']}; use another name")
      self.history.append(old)
      entry["attempt"] = old["attempt"] + 1
    else:
      self._room(self.checks)
      entry["attempt"] = 1
    self.checks[entry["name"]] = entry
    return entry

  def _base(self, item: dict) -> dict:
    ref = _text(item, "requirement_id")
    if ref not in self.requirements:
      raise LedgerError(f"no requirement {ref}")
    return {"name": _text(item, "name"), "requirement_id": ref, "error": ""}

  def check_value(self, item: dict) -> dict:
    """Computes one value with units and compares it with a limit."""
    entry = {**self._base(item), "type": "value", "formula": item.get("formula") or "",
             "expression": item.get("expression") or "", "op": item.get("op") or "<=", "assumptions": []}
    inputs = item.get("inputs") or {}
    if not isinstance(inputs, dict):
      raise LedgerError("inputs maps each name to {value, unit, evidence_id or assumption}")
    entry["inputs"] = inputs
    pairs = {}
    try:
      for name, spec in inputs.items():
        if not isinstance(spec, dict):
          raise LedgerError(f"input {name} is {{value, unit, evidence_id or assumption}}")
        ref = spec.get("evidence_id")
        if ref and ref not in self.evidence:
          raise LedgerError(f"input {name}: no evidence {ref}")
        if ref:
          self._matches(name, spec, self.evidence[ref])
        else:
          entry["assumptions"].append(f"{name}: {spec.get('assumption') or 'no source given'}")
        pairs[name] = (spec.get("value"), spec.get("unit") or "")
      unit = item.get("limit_unit") or ""
      if entry["formula"]:
        value, result_unit = formulas.run(entry["formula"], pairs)
        actual = calc.convert(value, result_unit, unit)
      else:
        result = calc.evaluate(entry["expression"], {k: calc.quantity(*v) for k, v in pairs.items()})
        if not isinstance(result, calc.Q):
          result = calc.Q(calc.number(result))
        try:
          actual = float(result.to(calc.quantity(1, unit).units).magnitude)
        except calc.pint.PintError as exc:
          raise calc.CalcError(f"the result does not have the unit {unit!r}: {exc}") from None
      limit = calc.number(item.get("limit"))
      ok = calc.compare(actual, entry["op"], limit, abs(calc.number(item.get("tolerance") or 0)))
      entry.update(actual=actual, limit=limit, unit=unit, status=VERIFIED if ok else FAILED)
    except (calc.CalcError, LedgerError) as exc:
      entry.update(actual=None, limit=item.get("limit"), unit="", status=UNABLE, error=str(exc)[:500])
    return self._store(entry)

  @staticmethod
  def _matches(name: str, spec: dict, evidence: dict) -> None:
    """Refuses an input that cites evidence holding a different value."""
    if not isinstance(evidence["value"], (int, float)) or isinstance(evidence["value"], bool):
      return
    cited = evidence["value"]
    if evidence["unit"]:
      cited = calc.convert(cited, evidence["unit"], spec.get("unit") or "")
    if abs(calc.number(spec.get("value")) - cited) > 1e-6 * max(1.0, abs(cited)):
      raise LedgerError(f"input {name} is {spec.get('value')} {spec.get('unit') or ''} but {evidence['id']} says"
                        f" {evidence['value']} {evidence['unit']}")

  async def check_table(self, item: dict) -> dict:
    """Recomputes an expression on every row of a delivered table and compares it with a limit."""
    entry = {**self._base(item), "type": "table", "path": _text(item, "path"), "sheet": item.get("sheet") or "",
             "expression": _text(item, "expression"), "op": item.get("op") or "<=", "limit": item.get("limit"),
             "where": item.get("where") or "", "tolerance": item.get("tolerance") or 0, "assumptions": [], "failures": [], "rows": 0}
    try:
      name, data = await self.load(entry["path"])
      rows = documents.table(name, data, entry["sheet"] or None)
      tolerance = abs(calc.number(item.get("tolerance") or 0))
      for n, row in enumerate(rows, 2):
        names = {k: _cell(v) for k, v in row.items() if k}
        if entry["where"] and not calc.evaluate(entry["where"], names):
          continue
        entry["rows"] += 1
        actual = calc.number(calc.evaluate(entry["expression"], names))
        limit = calc.number(calc.evaluate(str(entry["limit"]), names))
        if not calc.compare(actual, entry["op"], limit, tolerance):
          label = next((str(v) for v in row.values() if v not in (None, "")), "")
          entry["failures"].append(f"row {n} ({label}): {actual:.6g} is not {entry['op']} {limit:.6g}")
      if not entry["rows"]:
        raise calc.CalcError("no row matches, so nothing was checked")
      entry["status"] = FAILED if entry["failures"] else VERIFIED
      entry["failed_rows"] = len(entry["failures"])
      entry["failures"] = entry["failures"][:40]
    except (calc.CalcError, documents.Unreadable, UnicodeError) as exc:
      entry.update(status=UNABLE, error=str(exc)[:500])
    except Exception as exc:  # the container could not read the file
      entry.update(status=MISSING, error=str(exc)[:500])
    return self._store(entry)

  async def check_text(self, item: dict) -> dict:
    """Checks that a delivered document states each of the given passages."""
    wanted = [str(t) for t in item.get("contains") or [] if str(t).strip()]
    if not wanted:
      raise LedgerError("contains lists the passages to find")
    entry = {**self._base(item), "type": "text", "path": _text(item, "path"), "contains": wanted, "assumptions": []}
    try:
      parts = await self.segments(entry["path"])
      entry["failures"] = [f"not found: {t[:200]}" for t in wanted if not documents.find_quote(parts, t)]
      entry["status"] = FAILED if entry["failures"] else VERIFIED
    except documents.Unreadable as exc:
      entry.update(status=UNABLE, error=str(exc)[:500])
    except Exception as exc:
      entry.update(status=MISSING, error=str(exc)[:500])
    return self._store(entry)

  # ---- the gate

  async def _rerun(self) -> None:
    """Repeats every check that reads a deliverable, so an old pass never covers a changed file."""
    for name, entry in list(self.checks.items()):
      if entry["type"] not in ("table", "text"):
        continue
      history, attempt = len(self.history), entry["attempt"]
      again = await (self.check_table(entry) if entry["type"] == "table" else self.check_text(entry))
      del self.history[history:]
      if again["status"] != entry["status"]:
        self.history.append(entry)
      else:
        again["attempt"] = attempt

  def requirement_status(self, ref: str) -> str:
    states = [c["status"] for c in self.checks.values() if c["requirement_id"] == ref]
    if not states:
      return MISSING
    return next((s for s in (FAILED, MISSING, UNABLE) if s in states), VERIFIED)

  async def gate(self) -> dict:
    """Runs every final check; returns `{outcome, issues}`. No model output can change the result."""
    issues: list[Issue] = []

    def add(critical, kind, ref, text):
      issues.append(Issue(critical, kind, ref, text))

    await self._rerun()
    if not self.deliverables:
      add(True, "incomplete deliverable", "deliverables", "no deliverable was declared")
    for path, entry in self.deliverables.items():
      try:
        name, data = await self.load(path)
      except Exception as exc:
        add(True, "incomplete deliverable", path, f"cannot be read: {str(exc)[:200]}")
        continue
      errors, warnings = documents.problems(name, data)
      if entry["members"]:
        try:
          with documents._zip(data) as z:
            lost = sorted(set(entry["members"]) - set(z.namelist()))
          errors += [f"missing member {m}" for m in lost]
        except documents.Unreadable as exc:
          errors.append(str(exc))
      for text in dict.fromkeys(errors):
        add(True, "incomplete deliverable", path, text)
      for text in warnings:
        add(False, "incomplete deliverable", path, text)
    if not self.requirements:
      add(True, "missing evidence", "requirements", "no requirement was recorded, so nothing was verified")
    for ref, req in self.requirements.items():
      if req["withdrawn"]:
        add(False, "unresolved assumption", ref, f"withdrawn: {req['withdrawn']}")
        continue
      state = self.requirement_status(ref)
      if state == MISSING and not any(c["requirement_id"] == ref for c in self.checks.values()):
        add(req["hard"], "missing evidence", ref, f"no check covers: {req['description'][:200]}")
      for check in self.checks.values():
        if check["requirement_id"] != ref or check["status"] == VERIFIED:
          continue
        if check["status"] == FAILED:
          detail = "; ".join(check.get("failures") or []) or (
              f"{check.get('actual'):.6g} {check.get('unit')} is not {check['op']} {check.get('limit'):.6g}")
          add(req["hard"], "constraint violation", ref, f"{check['name']}: {detail[:1500]}")
        else:
          add(req["hard"], "calculation error", ref, f"{check['name']}: {check['status']}: {check['error']}")
    used = {spec.get("evidence_id") for c in self.checks.values() if c["type"] == "value"
            for spec in c["inputs"].values() if isinstance(spec, dict)}
    used |= {e for r in self.requirements.values() if not r["withdrawn"] for e in r["evidence_ids"]}
    for ref, ev in self.evidence.items():
      if ev["status"] in (FAILED, MISSING):
        # Only evidence a result stands on can block; a mistaken note nobody uses is reported.
        add(ref in used, "incorrect source selection", ref, f"{ev['source']}: {ev['note']}: {ev['claim'][:160]}")
      elif ev["status"] == UNABLE and ref in used:
        add(False, "missing evidence", ref, f"{ev['source']}: {ev['note']}")
    for ref, conflict in self.conflicts.items():
      if conflict["status"] == CONFLICTING:
        add(True, "revision conflict", ref, f"no documented rule settles: {conflict['subject'][:200]}")
    for check in self.checks.values():
      for text in check["assumptions"]:
        add(False, "unresolved assumption", check["name"], text)
    outcome = "BLOCKED" if any(i.critical for i in issues) else "NEEDS REVIEW" if issues else "VERIFIED"
    return {"outcome": outcome, "issues": issues}

  def digest(self) -> str:
    """A short restatement of the ledger, for a conversation whose early turns were removed."""
    lines = ["Ledger so far (kept by the harness; use these ids):"]
    lines += [f"{k} [{e['status']}] {e['claim'][:120]} = {e['value']} {e['unit']} ({e['source']} {e['location']})"
              for k, e in list(self.evidence.items())[-120:]]
    lines += [f"{k} {'HARD' if r['hard'] else 'soft'} [{self.requirement_status(k)}] {r['description'][:140]}"
              for k, r in self.requirements.items() if not r["withdrawn"]]
    lines += [f"{k} [{c['status']}] {c['subject'][:120]}" for k, c in self.conflicts.items()]
    lines += [f"deliverable {p}" for p in self.deliverables]
    return "\n".join(lines)[:24_000]

  def export(self) -> dict[str, Any]:
    return {
        "evidence": list(self.evidence.values()),
        "requirements": [{**r, "status": self.requirement_status(k)} for k, r in self.requirements.items()],
        "conflicts": list(self.conflicts.values()), "checks": list(self.checks.values()),
        "superseded_checks": self.history, "deliverables": list(self.deliverables.values()), "repairs": self.repairs,
    }


def _states(quote: str, value: float) -> bool:
  """Whether a number equal to `value` appears in `quote`."""
  import re
  for token in re.findall(r"[-+]?(?:\d[\d,]*\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", quote):
    try:
      if abs(abs(calc.number(token)) - abs(value)) <= 1e-9 * max(1.0, abs(value)):
        return True
    except calc.CalcError:
      continue
  return False


def _cell(value: Any) -> Any:
  if value is None:
    return ""
  try:
    return calc.number(value)
  except calc.CalcError:
    return str(value)
