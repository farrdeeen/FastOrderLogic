from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import text
from database import get_db

router = APIRouter(prefix="/states", tags=["States"])

@router.get("/list")
def get_states(db: Session = Depends(get_db)):
    """The table is `state` (state_id, name, abbreviation) — there is no `states`.

    Shape matches /dropdowns/states/list exactly, because every caller falls back
    to that one and must not see two different payloads depending on which
    request won.
    """
    rows = db.execute(
        text("SELECT state_id, name, abbreviation FROM state ORDER BY name ASC")
    ).fetchall()
    return [
        {"state_id": r.state_id, "name": r.name, "abbreviation": r.abbreviation}
        for r in rows
    ]
