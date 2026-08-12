"""Minimal .xlsx reader — stdlib only.

An .xlsx is a zip of XML, so reading one needs no third-party package. This
exists instead of openpyxl because the deploy VM's venv has already refused a
pip reinstall once (see the httpx note in requirements.txt), and a bulk-order
upload is not worth a dependency that can break the deploy.

Scope is deliberately small: values only. No formatting, no formulas (the
cached result is returned), no dates as datetime — a date cell comes back as
its serial number, and callers that care format it themselves. That covers the
dispatch sheets, which are plain text/number grids.
"""

import re
import zipfile
from xml.etree import ElementTree

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_COL_RE = re.compile(r"^([A-Z]+)")


def _col_index(cell_ref: str) -> int:
    """'A1' -> 0, 'B7' -> 1, 'AA3' -> 26."""
    letters = _COL_RE.match(cell_ref or "")
    if not letters:
        return 0
    index = 0
    for char in letters.group(1):
        index = index * 26 + (ord(char) - 64)
    return index - 1


def _text_of(element) -> str:
    """Join every <t> under an element — a styled cell splits into <r> runs."""
    return "".join(node.text or "" for node in element.iter(f"{_NS}t"))


def _shared_strings(archive: zipfile.ZipFile) -> list:
    try:
        root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return [_text_of(si) for si in root.findall(f"{_NS}si")]


def _first_sheet_path(archive: zipfile.ZipFile) -> str:
    names = [n for n in archive.namelist() if n.startswith("xl/worksheets/sheet")]
    if not names:
        raise ValueError("No worksheet found in workbook")
    # sheet1.xml before sheet10.xml — plain sort would get that backwards.
    return sorted(names, key=lambda n: int(re.sub(r"\D", "", n) or 0))[0]


def _cell_value(cell, strings: list):
    kind = cell.get("t")
    if kind == "inlineStr":
        return _text_of(cell).strip() or None
    value_node = cell.find(f"{_NS}v")
    if value_node is None or value_node.text is None:
        return None
    raw = value_node.text
    if kind == "s":
        try:
            return strings[int(raw)].strip() or None
        except (ValueError, IndexError):
            return None
    if kind == "b":
        return raw == "1"
    if kind in ("str", "e"):
        return raw.strip() or None
    try:
        number = float(raw)
    except ValueError:
        return raw.strip() or None
    return int(number) if number.is_integer() else number


def read_rows(source) -> list:
    """Read the first worksheet as a list of row lists (ragged rows padded).

    *source* is anything zipfile accepts: a path, or a BytesIO of the upload.
    """
    with zipfile.ZipFile(source) as archive:
        strings = _shared_strings(archive)
        root = ElementTree.fromstring(archive.read(_first_sheet_path(archive)))

    rows = []
    width = 0
    for row in root.iter(f"{_NS}row"):
        cells = {}
        for cell in row.findall(f"{_NS}c"):
            value = _cell_value(cell, strings)
            if value is not None:
                cells[_col_index(cell.get("r", ""))] = value
        if not cells:
            rows.append([])
            continue
        width = max(width, max(cells) + 1)
        rows.append([cells.get(i) for i in range(max(cells) + 1)])

    return [row + [None] * (width - len(row)) for row in rows]


if __name__ == "__main__":
    import sys

    sample = sys.argv[1] if len(sys.argv) > 1 else None
    if not sample:
        print("usage: python xlsx_reader.py <file.xlsx>")
        raise SystemExit(1)
    data = read_rows(sample)
    assert data, "no rows read"
    assert len(set(len(r) for r in data)) == 1, "rows not padded to equal width"
    print(f"{len(data)} rows x {len(data[0])} cols")
    for row in data[:3]:
        print(row)
