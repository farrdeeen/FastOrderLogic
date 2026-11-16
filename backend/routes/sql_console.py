"""
routes/sql_console.py
─────────────────────
SQL Query tab on the dashboard — run SELECT / UPDATE against the live DB and keep
named queries to re-run with one tap.

POST   /sql/run          {sql, confirm?, expected_rows?}
POST   /sql/export       {columns, rows, name?} → .xlsx of the result on screen
GET    /sql/saved
POST   /sql/saved        {id?, name, sql}   — id present = overwrite
DELETE /sql/saved/{id}

Super admin only (`sql-query` feature, demo denied). The statement filter below
is the safety property, not the UI: one statement, SELECT or UPDATE, no
comments that MySQL might execute, UPDATE must carry a WHERE.

SELECT runs inside a READ ONLY transaction (so a stored function cannot write)
with a 15s MAX_EXECUTION_TIME and a 500-row cap.

UPDATE is two calls. The first runs it, reads the row count and rolls back. The
second (confirm=true) must see the same count or it rolls back again and
reports the new one — the rows moved between preview and apply.
"""

import logging
import re
import time
from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from database import SessionLocal, engine
from auth.clerk_auth import require_feature
from services.xlsx_writer import write_sheet

logger = logging.getLogger(__name__)
require_sql = require_feature("sql-query")
router = APIRouter(prefix="/sql", tags=["SQL Console"])

ROW_CAP = 500
TIMEOUT_MS = 15000


# ─── Statement filter ────────────────────────────────────────────────────────
def _scan(sql: str):
    """Return (clean, masked).

    clean  — the SQL with `--`/`#` comments removed, string literals intact; this
             is what runs.
    masked — the same with every quoted literal blanked; keyword checks run on
             this so `WHERE note = 'DROP; x'` cannot fool them.
    Raises ValueError on a block comment (MySQL executes `/*! ... */`) or an
    unterminated quote.
    """
    clean, masked = [], []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == "\\" and c != "`":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:  # doubled quote escape
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValueError("Unterminated quote")
            clean.append(sql[i : j + 1])
            # Backtick identifiers stay visible to the checks; values are blanked.
            masked.append(sql[i : j + 1] if c == "`" else c + c)
            i = j + 1
        elif c == "/" and sql.startswith("/*", i):
            raise ValueError("Block comments (/* */) are not allowed")
        elif c == "#" or (sql.startswith("--", i) and (i + 2 >= n or sql[i + 2] in " \t\r\n")):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            clean.append(" ")
            masked.append(" ")
        else:
            clean.append(c)
            masked.append(c)
            i += 1
    return "".join(clean).strip(), "".join(masked).strip()


def check_sql(sql: str):
    """Return (kind, runnable_sql) or raise ValueError with a user-facing reason."""
    if not sql or not sql.strip():
        raise ValueError("Query is empty")
    clean, masked = _scan(sql)
    if masked.endswith(";"):
        clean, masked = clean[:-1].rstrip(), masked[:-1].rstrip()
    if ";" in masked:
        raise ValueError("Only one statement at a time")
    m = re.match(r"\s*(\w+)", masked)
    kind = m.group(1).upper() if m else ""
    up = masked.upper()
    if kind == "SELECT":
        if re.search(r"\bINTO\b", up):
            raise ValueError("SELECT … INTO is not allowed")
        if re.search(r"\bFOR\s+(UPDATE|SHARE)\b|\bLOCK\s+IN\s+SHARE\s+MODE\b", up):
            raise ValueError("Locking reads are not allowed")
        if not re.search(r"\bLIMIT\s+\d+\s*(?:(?:,|OFFSET)\s*\d+\s*)?$", up):
            clean += f" LIMIT {ROW_CAP + 1}"
        # Optimizer hint must sit right after the first SELECT keyword.
        clean = re.sub(r"^\s*select", f"SELECT /*+ MAX_EXECUTION_TIME({TIMEOUT_MS}) */", clean, count=1, flags=re.I)
        return "select", clean
    if kind == "UPDATE":
        if not re.search(r"\bWHERE\b", up):
            raise ValueError("UPDATE needs a WHERE clause")
        return "update", clean
    raise ValueError("Only SELECT and UPDATE are allowed")


def _cell(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, Decimal):
        return float(v) if v % 1 else int(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + v.hex()
    return str(v)


def _db_error(err: DBAPIError) -> HTTPException:
    orig = getattr(err, "orig", None)
    args = getattr(orig, "args", None) or ()
    msg = args[1] if len(args) > 1 else str(orig or err)
    return HTTPException(status_code=400, detail=f"MySQL: {msg}")


# ─── Run ─────────────────────────────────────────────────────────────────────
class RunIn(BaseModel):
    sql: str
    confirm: bool = False
    expected_rows: Optional[int] = None


@router.post("/run")
def run_sql(body: RunIn, user=Depends(require_sql)):
    try:
        kind, sql = check_sql(body.sql)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    started = time.monotonic()
    with engine.connect() as conn:
        try:
            if kind == "select":
                # Applies to the next transaction, which the SELECT opens.
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                res = conn.exec_driver_sql(sql.replace("%", "%%"))
                cols = list(res.keys())
                rows = [[_cell(v) for v in r] for r in res.fetchmany(ROW_CAP + 1)]
                conn.rollback()
                return {
                    "kind": "select",
                    "columns": cols,
                    "rows": rows[:ROW_CAP],
                    "truncated": len(rows) > ROW_CAP,
                    "ms": int((time.monotonic() - started) * 1000),
                }

            res = conn.exec_driver_sql(sql.replace("%", "%%"))
            count = res.rowcount
            ms = int((time.monotonic() - started) * 1000)
            if not body.confirm or body.expected_rows != count:
                conn.rollback()
                return {
                    "kind": "update",
                    "applied": False,
                    "rows": count,
                    "changed_since_preview": body.confirm,
                    "ms": ms,
                }
            conn.commit()
            logger.warning("SQL console UPDATE by %s — %s rows: %s", user.get("sub"), count, sql)
            return {"kind": "update", "applied": True, "rows": count, "ms": ms}
        except DBAPIError as e:
            conn.rollback()
            raise _db_error(e)


# ─── Excel export ────────────────────────────────────────────────────────────
class ExportIn(BaseModel):
    columns: list
    rows: list
    name: Optional[str] = None


@router.post("/export")
def export_xlsx(body: ExportIn, _=Depends(require_sql)):
    # Exports exactly what the screen shows, so the query is not run twice —
    # the rows are already capped at ROW_CAP by /run.
    if len(body.rows) > ROW_CAP:
        raise HTTPException(status_code=400, detail="Too many rows")
    headers = [str(c) for c in body.columns]
    rows = [[v if isinstance(v, (int, float, bool)) or v is None else str(v) for v in r] for r in body.rows]
    widths = [
        min(60, max(8, len(h), *(len(str(r[i])) for r in rows if i < len(r) and r[i] is not None)) + 2)
        for i, h in enumerate(headers)
    ]
    name = re.sub(r"[^A-Za-z0-9._ -]+", "", body.name or "").strip() or "query"
    blob = write_sheet(headers, rows, sheet_name=name[:31], widths=widths)
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'},
    )


# ─── Saved queries ───────────────────────────────────────────────────────────
_PROVISIONED = False


def _ensure_table(db):
    global _PROVISIONED
    if _PROVISIONED:
        return
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS sql_saved_query (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            name        VARCHAR(120) NOT NULL,
            sql_text    TEXT NOT NULL,
            created_by  VARCHAR(64) NULL,
            updated_at  DATETIME NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """))
    db.commit()
    _PROVISIONED = True


class SavedIn(BaseModel):
    id: Optional[int] = None
    name: str
    sql: str


def _list(db):
    rows = db.execute(text(
        "SELECT id, name, sql_text, updated_at FROM sql_saved_query ORDER BY name"
    )).mappings().all()
    return [
        {"id": r["id"], "name": r["name"], "sql": r["sql_text"], "updated_at": _cell(r["updated_at"])}
        for r in rows
    ]


@router.get("/saved")
def list_saved(_=Depends(require_sql)):
    db = SessionLocal()
    try:
        _ensure_table(db)
        return _list(db)
    finally:
        db.close()


@router.post("/saved")
def save_query(body: SavedIn, user=Depends(require_sql)):
    name = body.name.strip()[:120]
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    try:
        check_sql(body.sql)  # never store something the run endpoint would refuse
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db = SessionLocal()
    try:
        _ensure_table(db)
        params = {"name": name, "sql": body.sql.strip(), "by": user.get("sub"), "now": datetime.now()}
        if body.id:
            res = db.execute(text(
                "UPDATE sql_saved_query SET name=:name, sql_text=:sql, updated_at=:now WHERE id=:id"
            ), {**params, "id": body.id})
            if not res.rowcount:
                raise HTTPException(status_code=404, detail="Saved query not found")
        else:
            db.execute(text(
                "INSERT INTO sql_saved_query (name, sql_text, created_by, updated_at) "
                "VALUES (:name, :sql, :by, :now)"
            ), params)
        db.commit()
        return _list(db)
    finally:
        db.close()


@router.delete("/saved/{query_id}")
def delete_saved(query_id: int, _=Depends(require_sql)):
    db = SessionLocal()
    try:
        _ensure_table(db)
        db.execute(text("DELETE FROM sql_saved_query WHERE id=:id"), {"id": query_id})
        db.commit()
        return _list(db)
    finally:
        db.close()
