"""
POST /customers/create writes only the `customer` table: never offline_customer,
reuses a mobile already on file, and a taken email is a 409, not a 500.
In-memory SQLite runs the route's real SQL. Run: python tests/test_customer_create.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from routes.customers import create_customer


def _db():
    db = sessionmaker(bind=create_engine("sqlite://"))()
    db.execute(text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT, "
                    "mobile TEXT UNIQUE, email TEXT UNIQUE, gst_number TEXT)"))
    db.execute(text("CREATE TABLE offline_customer (customer_id INTEGER PRIMARY KEY, name TEXT, mobile TEXT)"))
    db.execute(text("CREATE TABLE address (address_id INTEGER PRIMARY KEY, customer_id INT, "
                    "offline_customer_id INT, name TEXT, mobile TEXT, pincode TEXT, address_line TEXT, "
                    "locality TEXT, city TEXT, state_id INT, landmark TEXT, alternate_phone TEXT, address_type TEXT)"))
    return db


def test_single_table():
    db = _db()
    r = create_customer({"name": "A", "mobile": "9000000001", "customer_type": "offline",
                         "address_line": "1 St", "city": "Delhi", "pincode": "110001", "state_id": 7}, db)
    assert db.execute(text("SELECT COUNT(*) FROM offline_customer")).scalar() == 0
    assert db.execute(text("SELECT customer_id FROM customer WHERE mobile='9000000001'")).scalar() == r["customer_id"]
    assert db.execute(text("SELECT customer_id, offline_customer_id FROM address")).one() == (r["customer_id"], None)

    again = create_customer({"name": "A2", "mobile": "9000000001"}, db)
    assert again["customer_id"] == r["customer_id"]
    assert db.execute(text("SELECT COUNT(*) FROM customer")).scalar() == 1


def test_taken_email_is_409():
    db = _db()
    create_customer({"name": "A", "mobile": "9000000001", "email": "a@x.in"}, db)
    try:
        create_customer({"name": "B", "mobile": "9000000002", "email": "a@x.in"}, db)
        raise AssertionError("expected 409")
    except HTTPException as e:
        assert e.status_code == 409


if __name__ == "__main__":
    test_single_table()
    test_taken_email_is_409()
    print("ok")
