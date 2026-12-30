"""Reads project files inside the harness, so checks never rely on what the model says a file contains.

Bytes come from the task container through the protocol; parsing happens here on hard-capped input. Every returned
segment has a location (page, sheet, cell row, paragraph or line).
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile

MAX_UNPACKED = 200 << 20
MAX_ROWS = 20_000


class Unreadable(Exception):
  """The file's text cannot be extracted here. This is not evidence that it is wrong."""


def _zip(data: bytes) -> zipfile.ZipFile:
  try:
    z = zipfile.ZipFile(io.BytesIO(data))
  except zipfile.BadZipFile as exc:
    raise Unreadable(f"not a readable zip container: {exc}") from None
  if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
    raise Unreadable("the archive unpacks to more than 200 MB")
  return z


def member(data: bytes, name: str) -> bytes:
  """Returns one member of a zip archive."""
  with _zip(data) as z:
    try:
      return z.read(name)
    except KeyError:
      raise Unreadable(f"the archive has no member {name!r}; it has {z.namelist()[:40]}") from None
    except (RuntimeError, zipfile.BadZipFile) as exc:
      raise Unreadable(str(exc)) from None


def workbook(data: bytes, values: bool = True):
  import openpyxl  # imported late: most tasks never need every parser
  _zip(data).close()
  try:
    return openpyxl.load_workbook(io.BytesIO(data), data_only=values)
  except Exception as exc:  # openpyxl raises many types on a damaged workbook
    raise Unreadable(f"not a readable workbook: {type(exc).__name__}: {exc}") from None


def _dxf(text: str) -> list[tuple[str, str]]:
  lines = text.splitlines()
  out, entity = [], ""
  for i in range(0, len(lines) - 1, 2):
    code, value = lines[i].strip(), lines[i + 1].strip()
    if code == "0":
      entity = value
    elif code in ("1", "3") and entity in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF", "DIMENSION") and value:
      clean = re.sub(r"\\P", " ", value)
      clean = re.sub(r"\\[A-Za-z][^;\\]*;|[{}]", "", clean)
      out.append((f"line {i + 2} {entity}", clean))
  return out


def segments(name: str, data: bytes) -> list[tuple[str, str]]:
  """Extracts `(location, text)` pairs from a document.

  Raises:
    Unreadable: When there is no text layer or parser for it.
  """
  ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
  try:
    if ext == "pdf" or data[:5] == b"%PDF-":
      import pypdf
      reader = pypdf.PdfReader(io.BytesIO(data))
      out = [(f"page {n}", page.extract_text() or "") for n, page in enumerate(reader.pages, 1)]
      if not any(t.strip() for _, t in out):
        raise Unreadable("the PDF has no text layer; look at its pages with view_page")
      return out
    if ext in ("xlsx", "xlsm"):
      out = []
      for ws in workbook(data).worksheets:
        for row in ws.iter_rows(max_row=MAX_ROWS):
          cells = [f"{c.coordinate}={c.value}" for c in row if c.value is not None]
          if cells:
            out.append((f"{ws.title}!{row[0].row}", " | ".join(cells)))
      return out
    if ext == "docx":
      import docx
      _zip(data).close()
      doc = docx.Document(io.BytesIO(data))
      out = [(f"paragraph {n}", p.text) for n, p in enumerate(doc.paragraphs, 1) if p.text.strip()]
      for t, table in enumerate(doc.tables, 1):
        out += [(f"table {t} row {r}", " | ".join(c.text for c in row.cells)) for r, row in enumerate(table.rows, 1)]
      return out
  except Unreadable:
    raise
  except Exception as exc:  # damaged or hostile input: report it, never crash the task
    raise Unreadable(f"{type(exc).__name__}: {exc}") from None
  if b"\0" in data[:8192]:
    raise Unreadable("a binary format without a text extractor")
  text = data.decode("utf-8", "replace")
  if ext == "dxf":
    return _dxf(text)
  return [(f"line {n}", line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]


def squash(text: str) -> str:
  """Normalizes case, whitespace and typographic variants before a quote is searched."""
  for a, b in (("\u2013", "-"), ("\u2014", "-"), ("\u2212", "-"), ("\u2019", "'"), ("\u201c", '"'),
               ("\u201d", '"'), ("\u00a0", " ")):
    text = text.replace(a, b)
  return re.sub(r"\s+", "", text).lower()


def find_quote(parts: list[tuple[str, str]], quote: str) -> str | None:
  """Returns the location where `quote` occurs, or None."""
  wanted = squash(quote)
  if not wanted:
    return None
  for location, text in parts:
    if wanted in squash(text):
      return location
  joined, starts = "", []
  for location, text in parts:
    starts.append((len(joined), location))
    joined += squash(text)
  at = joined.find(wanted)
  if at < 0:
    return None
  return next(loc for start, loc in reversed(starts) if start <= at)


def table(name: str, data: bytes, sheet: str | None = None) -> list[dict]:
  """Reads a CSV file or a workbook sheet as rows keyed by the header row."""
  if name.lower().endswith((".xlsx", ".xlsm")):
    book = workbook(data)
    if sheet and sheet not in book.sheetnames:
      raise Unreadable(f"no sheet {sheet!r}; the sheets are {book.sheetnames}")
    ws = book[sheet] if sheet else book.worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True, max_row=MAX_ROWS)]
  else:
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"))))[:MAX_ROWS]
  rows = [r for r in rows if any(c not in (None, "") for c in r)]
  if len(rows) < 2:
    raise Unreadable("the table has no data rows")
  header = [re.sub(r"\W+", "_", str(h or "").strip()).strip("_") for h in rows[0]]
  return [dict(zip(header, r)) for r in rows[1:]]


def problems(name: str, data: bytes, depth: int = 0) -> tuple[list[str], list[str]]:
  """Opens a deliverable the way a reader would; returns `(errors, warnings)`."""
  errors, warnings = [], []
  ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
  if not data:
    return [f"{name} is empty"], []
  try:
    if ext == "zip":
      with _zip(data) as z:
        bad = z.testzip()
        if bad:
          errors.append(f"{name}: damaged member {bad}")
        names = [i.filename for i in z.infolist() if not i.is_dir()]
        if not names:
          errors.append(f"{name} holds no files")
        if any(n.startswith("/") or ".." in n.split("/") for n in names):
          errors.append(f"{name} holds an unsafe member path")
        for n in names[:200] if depth == 0 else []:
          e, w = problems(n, z.read(n), 1)
          errors += [f"{name}!{x}" for x in e]
          warnings += [f"{name}!{x}" for x in w]
    elif ext in ("xlsx", "xlsm"):
      cached, formulas = workbook(data), workbook(data, values=False)
      for ws in formulas.worksheets:
        empty = 0
        for row in ws.iter_rows(max_row=MAX_ROWS):
          for cell in row:
            value = cached[ws.title][cell.coordinate].value if ws.title in cached.sheetnames else None
            if isinstance(value, str) and re.match(r"#(REF|DIV/0|VALUE|NAME|N/A|NUM|NULL)", value):
              errors.append(f"{name} {ws.title}!{cell.coordinate} holds {value}")
            if isinstance(cell.value, str) and cell.value.startswith("=") and value is None:
              empty += 1
        if empty:
          warnings.append(f"{name} {ws.title}: {empty} formula cells have no stored value, so a reader that does not"
                          " recalculate sees blanks")
    elif ext == "json":
      json.loads(data.decode("utf-8-sig"))
    elif ext in ("docx", "pdf"):
      if not any(t.strip() for _, t in segments(name, data)):
        errors.append(f"{name} has no text")
    elif ext == "py":
      compile(data, name, "exec")
    elif ext == "ifc" and not data.lstrip()[:12].startswith(b"ISO-10303-21"):
      errors.append(f"{name} is not a STEP/IFC file")
    elif ext == "dxf" and b"ENTITIES" not in data:
      errors.append(f"{name} has no ENTITIES section")
  except Unreadable as exc:
    (warnings if ext == "pdf" else errors).append(f"{name}: {exc}")
  except (ValueError, SyntaxError, RuntimeError, zipfile.BadZipFile) as exc:
    errors.append(f"{name}: {type(exc).__name__}: {exc}")
  return errors[:20], warnings[:20]


def render_page(name: str, data: bytes, page: int = 1, max_side: int = 1800) -> bytes:
  """Renders a PDF page, or shrinks an image, to PNG bytes."""
  from PIL import Image
  try:
    if data[:5] == b"%PDF-":
      import pypdfium2
      doc = pypdfium2.PdfDocument(data)
      if not 1 <= page <= len(doc):
        raise Unreadable(f"{name} has {len(doc)} pages")
      sheet = doc[page - 1]
      image = sheet.render(scale=min(4.0, max_side / max(sheet.get_size()))).to_pil()
    else:
      image = Image.open(io.BytesIO(data))
    image.thumbnail((max_side, max_side))
    out = io.BytesIO()
    image.convert("RGB").save(out, "PNG")
    return out.getvalue()
  except Unreadable:
    raise
  except Exception as exc:
    raise Unreadable(f"{type(exc).__name__}: {exc}") from None
