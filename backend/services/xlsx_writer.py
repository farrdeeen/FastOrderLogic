"""Minimal .xlsx writer — stdlib only. Sibling of xlsx_reader.

Same reasoning as the reader: an .xlsx is a zip of XML, and the deploy VM's venv
has already refused a pip reinstall once, so a dispatch export is not worth a
dependency that can break the deploy.

Scope: one sheet, a bold header row, text and numbers, and an optional solid
fill per row (the shipments export colours delayed / NDR / delivered rows the
way the page does). No formulas, no merged cells, no column styling beyond
widths. Strings are written inline rather than
through a shared-strings table — a few hundred dispatch rows do not need the
de-duplication, and it keeps the part count down.
"""

import re
from datetime import date, datetime
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

_WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

# Cell formats: 0 = plain (the implicit default), 1 = bold (the header), then the
# row fills — Excel's own "Bad" / "Neutral" / "Good" colours, which a client
# already knows how to read.
STYLE_PLAIN, STYLE_HEADER, STYLE_RED, STYLE_AMBER, STYLE_GREEN = 0, 1, 2, 3, 4
_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="5"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFFC7CE"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFFEB9C"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFC6EFCE"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="5">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="0" fillId="2" borderId="0" xfId="0" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="3" borderId="0" xfId="0" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="4" borderId="0" xfId="0" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""

# Excel rejects a file outright if a cell holds a codepoint XML forbids, which is
# how control characters pasted in from a PDF take a whole export down.
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _column_ref(index: int) -> str:
    """0 -> 'A', 25 -> 'Z', 26 -> 'AA'."""
    ref = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        ref = chr(65 + remainder) + ref
    return ref


def _cell(ref: str, value, style: int) -> str:
    attr = f' s="{style}"' if style else ""
    if value is None or value == "":
        # A filled row must stay filled across its blanks, or the colour band
        # breaks wherever a column is empty.
        return f'<c r="{ref}"{attr}/>' if style >= STYLE_RED else ""
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    elif isinstance(value, (datetime, date)):
        value = value.strftime("%d.%m.%Y")
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{attr}><v>{value}</v></c>'
    text = _ILLEGAL.sub("", str(value))
    return f'<c r="{ref}" t="inlineStr"{attr}><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def write_sheet(
    headers: list,
    rows: list,
    sheet_name: str = "Sheet1",
    widths: list = None,
    row_styles: list = None,
) -> bytes:
    """Build a one-sheet workbook and return its bytes.

    *rows* is a list of lists; cells may be str, int, float, bool, date, or None.
    *row_styles*, when given, is one STYLE_* per row (STYLE_PLAIN for no fill).
    """
    safe_name = re.sub(r"[\\/*?:\[\]]", "-", str(sheet_name or "Sheet1"))[:31] or "Sheet1"

    cols = ""
    if widths:
        entries = "".join(
            f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(widths)
        )
        cols = f"<cols>{entries}</cols>"

    body = [
        "<row r=\"1\">"
        + "".join(_cell(f"{_column_ref(i)}1", h, 1) for i, h in enumerate(headers))
        + "</row>"
    ]
    for row_number, row in enumerate(rows, start=2):
        style = row_styles[row_number - 2] if row_styles else STYLE_PLAIN
        cells = "".join(
            _cell(f"{_column_ref(i)}{row_number}", value, style) for i, value in enumerate(row)
        )
        body.append(f'<row r="{row_number}">{cells}</row>')

    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{cols}<sheetData>{''.join(body)}</sheetData></worksheet>"
    )

    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(safe_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _ROOT_RELS)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", _WORKBOOK_RELS)
        archive.writestr("xl/styles.xml", _STYLES)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()
