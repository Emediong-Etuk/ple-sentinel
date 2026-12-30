import io
import os

os.environ.setdefault("MODEL_NAME", "scripted-test-model")
os.environ.setdefault("MODEL_BASE_URL", "http://127.0.0.1:9/v1")
os.environ.setdefault("MODEL_API_KEY", "test-key-not-real")

import openpyxl
import pytest

from sentinel import ledger as ledger_lib


def xlsx(rows, title="Sheet1"):
  book = openpyxl.Workbook()
  book.active.title = title
  for row in rows:
    book.active.append(row)
  out = io.BytesIO()
  book.save(out)
  return out.getvalue()


@pytest.fixture
def files():
  """Synthetic project, not taken from any PLE task."""
  return {
      "/p/spec.txt": b"Section 1\nFeeder voltage drop shall not exceed 2.5 percent.\nDesign load is 120 A.\n",
      "/p/spec_rev1.txt": b"Design load is 100 A.\n",
      "/p/rules.txt": b"Revision 2 of the specification governs over revision 1.\n",
      "/p/out.csv": b"circuit,phases,amps,ampacity\nA1,3,100,120\nB2,3,90,80\nC3,1,10,5\n",
      "/p/load.xlsx": xlsx([["circuit", "amps"], ["A1", 120]]),
  }


@pytest.fixture
def book(files):
  async def read(path):
    if path not in files:
      raise FileNotFoundError(f"no such file: {path}")
    return files[path]
  return ledger_lib.Ledger(read)
