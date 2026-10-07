"""RTO tag on bulk remarks: set while the returned AWB is current, cleared by a
re-dispatch AWB, and stale tracking rows dropped so the new AWB re-enrols.
Runs the production SQL on in-memory SQLite. `python3 backend/tests/test_bulk_rto.py`
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services import shipment_tracker as st


def demo():
    assert st.rto_remark(None, True) == "[RTO]"
    assert st.rto_remark("held at hub", True) == "[RTO] held at hub"
    assert st.rto_remark("[RTO] held at hub", True) == "[RTO] held at hub"
    assert st.rto_remark("[RTO] held at hub", False) == "held at hub"
    assert st.rto_remark("[RTO]", False) is None
    assert st.rto_remark("x" * 255, True) == ("[RTO] " + "x" * 255)[:255]

    db = sessionmaker(bind=create_engine("sqlite://"))()
    db.execute(text("CREATE TABLE orders (order_id TEXT, bulk_po TEXT, awb_number TEXT, bulk_remark TEXT)"))
    db.execute(text("CREATE TABLE shipment_tracking (order_id TEXT, awb TEXT, state TEXT)"))
    st._TABLE_READY = True
    db.execute(text(
        "INSERT INTO orders VALUES "
        "('A','PO1','111',NULL), ('B','PO1','222','held'), ('C','PO1','NEW1','[RTO] keep'),"
        "('D',NULL,'444',NULL), ('E','PO1','555',NULL), ('F','PO1',NULL,'[RTO]')"
    ))
    db.execute(text(
        "INSERT INTO shipment_tracking VALUES "
        "('A','111','rto'), ('B','222','rto'), ('C','OLD1','rto'),"
        "('D','444','rto'), ('E','555','delivered'), ('F','666','rto')"
    ))
    db.commit()

    assert st.sync_redispatch(db) == 4
    remarks = dict(db.execute(text("SELECT order_id, bulk_remark FROM orders")).all())
    assert remarks == {
        "A": "[RTO]", "B": "[RTO] held",   # tagged, desk note kept
        "C": "keep",                        # re-dispatched: tag gone, note kept
        "D": None, "E": None,               # not bulk / not RTO
        "F": None,                          # AWB cleared: no longer RTO
    }, remarks
    tracked = {r[0] for r in db.execute(text("SELECT order_id FROM shipment_tracking")).all()}
    assert tracked == {"A", "B", "D", "E", "F"}, tracked   # C's dead row dropped
    assert st.sync_redispatch(db) == 0                     # idempotent
    print("ok")


if __name__ == "__main__":
    demo()
