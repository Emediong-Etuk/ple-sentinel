"""Fault injection: each test plants one realistic engineering failure and expects the gate to catch it."""

import io
import zipfile

import openpyxl
import pytest

from sentinel import documents
from sentinel import inventory
from sentinel import ledger as L
from sentinel import security


async def base(book, limit_quote="shall not exceed 2.5 percent"):
  await book.add_evidence(dict(claim="VD limit", value=2.5, unit="%", source="/p/spec.txt", quote=limit_quote))
  book.add_requirement(dict(description="Feeder VD", source="/p/spec.txt", kind="hard", evidence_ids=["EV-001"]))
  book.declare({"path": "/p/out.csv"})


def value_check(actual, **extra):
  return dict(requirement_id="RQ-001", name="vd", expression="v", op="<=", limit=2.5, limit_unit="%",
              inputs={"v": {"value": actual, "unit": "%", "evidence_id": extra.pop("evidence", "EV-002")}}, **extra)


async def stated(book, value, source="/p/spec.txt"):
  return await book.add_evidence(dict(claim="load", value=value, unit="A", source=source, quote=f"Design load is {value} A"))


async def test_verified_when_everything_holds(book):
  await base(book)
  book.check_value(dict(requirement_id="RQ-001", name="vd", expression="lim - 1", op="<=", limit=2.5,
                        inputs={"lim": {"value": 2.5, "unit": "", "evidence_id": "EV-001"}}))
  # 2.5 dimensionless against evidence in percent is a unit mismatch, and must not pass
  assert book.checks["vd"]["status"] == L.UNABLE
  book.check_value(dict(requirement_id="RQ-001", name="vd", expression="lim * 0.9", op="<=", limit=2.5, limit_unit="%",
                        inputs={"lim": {"value": 2.5, "unit": "%", "evidence_id": "EV-001"}}))
  result = await book.gate()
  assert result == {"outcome": "VERIFIED", "issues": []}
  assert len(book.history) == 1


async def test_quote_not_in_source(book):
  e = await book.add_evidence(dict(claim="x", value=3, source="/p/spec.txt", quote="shall not exceed 3 percent"))
  assert e["status"] == L.FAILED


async def test_value_not_in_its_quote(book):
  e = await book.add_evidence(dict(claim="x", value=3, source="/p/spec.txt", quote="shall not exceed 2.5 percent"))
  assert e["status"] == L.FAILED


async def test_missing_source(book):
  e = await book.add_evidence(dict(claim="x", value=3, source="/p/gone.pdf", quote="3"))
  assert e["status"] == L.MISSING


async def test_unreadable_source_is_unable_not_failed(book, files):
  files["/p/x.bin"] = b"\0\1\2"
  e = await book.add_evidence(dict(claim="x", value=3, source="/p/x.bin", quote="3"))
  assert e["status"] == L.UNABLE


async def test_evidence_in_workbook_has_location(book):
  e = await book.add_evidence(dict(claim="amps", value=120, source="/p/load.xlsx", quote="B2=120"))
  assert (e["status"], e["location"]) == (L.VERIFIED, "Sheet1!2")


async def test_hard_violation_blocks_and_repair_clears_it(book):
  await base(book)
  check = dict(value_check(3.1), inputs={"v": {"value": 3.1, "unit": "%", "assumption": "computed"}})
  book.check_value(check)
  result = await book.gate()
  assert result["outcome"] == "BLOCKED"
  assert [i.kind for i in result["issues"] if i.critical] == ["constraint violation"]
  book.check_value({**check, "inputs": {"v": {"value": 2.0, "unit": "%", "assumption": "computed"}}})
  assert (await book.gate())["outcome"] == "NEEDS REVIEW"  # an assumption remains
  assert book.checks["vd"]["attempt"] == 2


async def test_unchecked_hard_requirement_blocks_soft_does_not(book):
  await base(book)
  assert (await book.gate())["outcome"] == "BLOCKED"
  book.requirements["RQ-001"]["hard"] = False
  assert (await book.gate())["outcome"] == "NEEDS REVIEW"


async def test_withdrawal_never_yields_verified(book):
  await base(book)
  book.withdraw("RQ-001", "not applicable")
  assert (await book.gate())["outcome"] == "NEEDS REVIEW"


async def test_input_that_contradicts_its_evidence(book):
  await base(book)
  await stated(book, 120)
  out = book.check_value(dict(requirement_id="RQ-001", name="amps", expression="i", op="<=", limit=200, limit_unit="A",
                              inputs={"i": {"value": 100, "unit": "A", "evidence_id": "EV-002"}}))
  assert out["status"] == L.UNABLE and "EV-002 says 120" in out["error"]
  out = book.check_value(dict(requirement_id="RQ-001", name="amps", expression="i", op="<=", limit=200, limit_unit="A",
                              inputs={"i": {"value": 0.12, "unit": "kA", "evidence_id": "EV-002"}}))
  assert out["status"] == L.VERIFIED


async def test_conflict_needs_a_documented_rule(book):
  await base(book)
  await stated(book, 120)
  await stated(book, 100, "/p/spec_rev1.txt")
  c = book.add_conflict(dict(subject="load", evidence_ids=["EV-002", "EV-003"], governing_id="EV-002",
                             reason="it is newer"))
  assert c["status"] == L.CONFLICTING
  assert any(i.kind == "revision conflict" and i.critical for i in (await book.gate())["issues"])
  rule = await book.add_evidence(dict(claim="rule", source="/p/rules.txt", quote="Revision 2 of the specification governs"))
  c = book.add_conflict(dict(subject="load", evidence_ids=["EV-002", "EV-003"], governing_id="EV-002",
                             rule_evidence_id=rule["id"]))
  assert c["status"] == L.VERIFIED and len(book.conflicts) == 1


async def test_table_check_reads_the_delivered_file(book):
  await base(book)
  item = dict(requirement_id="RQ-001", name="amp", path="/p/out.csv", expression="ampacity", op=">=", limit="amps")
  out = await book.check_table(item)
  assert out["status"] == L.FAILED and out["rows"] == 3 and out["failed_rows"] == 2 and "B2" in out["failures"][0]
  out = await book.check_table({**item, "where": "phases == 3 and circuit != 'B2'"})
  assert out["status"] == L.VERIFIED and out["rows"] == 1
  out = await book.check_table({**item, "where": "phases == 9"})
  assert out["status"] == L.UNABLE  # checking nothing is not a pass
  out = await book.check_table({**item, "expression": "missing_col"})
  assert out["status"] == L.UNABLE


async def test_stale_pass_does_not_survive_a_changed_file(book, files):
  await base(book)
  item = dict(requirement_id="RQ-001", name="amp", path="/p/out.csv", expression="ampacity", op=">=", limit="amps",
              where="circuit == 'A1'", tolerance=5)
  assert (await book.check_table(item))["status"] == L.VERIFIED
  files["/p/out.csv"] = files["/p/out.csv"].replace(b"100,120", b"100,96")
  assert (await book.gate())["outcome"] == "VERIFIED"  # within the stated tolerance, which must be kept on a rerun
  files["/p/out.csv"] = files["/p/out.csv"].replace(b"100,96", b"100,60")
  result = await book.gate()
  assert result["outcome"] == "BLOCKED" and book.history[-1]["status"] == L.VERIFIED


async def test_text_check(book):
  await base(book)
  out = await book.check_text(dict(requirement_id="RQ-001", name="t", path="/p/spec.txt",
                                   contains=["design  LOAD is 120 A", "not there"]))
  assert out["status"] == L.FAILED and len(out["failures"]) == 1


async def test_check_name_cannot_hop_to_another_requirement(book):
  await base(book)
  book.add_requirement(dict(description="other", source="s", kind="hard"))
  check = dict(value_check(3.1), inputs={"v": {"value": 3.1, "unit": "%", "assumption": "a"}})
  book.check_value(check)
  with pytest.raises(L.LedgerError):
    book.check_value({**check, "requirement_id": "RQ-002"})


async def test_deliverables_are_opened(book, files):
  await base(book)
  book.checks.clear()
  out = io.BytesIO()
  with zipfile.ZipFile(out, "w") as z:
    z.writestr("a.json", "{broken")
  files["/p/s.zip"] = out.getvalue()
  book.declare({"path": "/p/s.zip", "members": ["a.json", "b.xlsx"]})
  book.declare({"path": "/p/none.docx"})
  text = " ".join(i.text for i in (await book.gate())["issues"] if i.kind == "incomplete deliverable")
  assert "missing member b.xlsx" in text and "a.json" in text and "cannot be read" in text


async def test_empty_ledger_is_blocked(book):
  assert (await book.gate())["outcome"] == "BLOCKED"


def test_uncached_formula_and_error_cells():
  wb = openpyxl.Workbook()
  wb.active["A1"], wb.active["A2"] = "=1+1", "#REF!"
  out = io.BytesIO()
  wb.save(out)
  errors, warnings = documents.problems("a.xlsx", out.getvalue())
  assert "#REF!" in errors[0] and "no stored value" in warnings[0]


@pytest.mark.parametrize("name", ["a.xlsx", "a.docx", "a.pdf", "a.zip"])
def test_damaged_files_never_crash(name):
  errors, warnings = documents.problems(name, b"%PDF-garbage" if name.endswith("pdf") else b"PK\x03\x04garbage")
  assert errors or warnings


def test_quote_across_lines():
  assert documents.find_quote([("line 1", "shall not"), ("line 2", "exceed 3%")], "Shall not exceed 3%") == "line 1"


def test_revision_families_are_flagged_not_decided():
  found = inventory.analyse([
      "/p/E-601_one_line_REV_A_SUPERSEDED.pdf", "/p/E-601_one_line.dxf", "/p/standard_rev2.pdf", "/p/standard_rev4.pdf",
      "/p/plan_1.dxf", "/p/plan_2.dxf", "/p/threshold.txt"])
  assert found["superseded"] == ["/p/E-601_one_line_REV_A_SUPERSEDED.pdf"]
  assert sorted(map(len, found["families"])) == [2, 2]


def test_security(monkeypatch):
  monkeypatch.setenv("MODEL_API_KEY", "supersecretvalue")
  assert "supersecret" not in security.redact("x supersecretvalue y hf_abcdefghijklmnopqrstu")
  assert "hf_abc" not in security.redact("hf_abcdefghijklmnopqrstu")
  for bad in ("rm -rf /", "rm -rf /app", "sudo rm -r -f /filesystem; ls", "kill -9 -1", "dd if=x of=/dev/sda"):
    assert security.refusal(bad), bad
  for fine in ("rm -rf /app/tmp/x", "rm -f a.txt", "kill 123", "dd if=a of=/dev/null", "ls /"):
    assert not security.refusal(fine), fine
