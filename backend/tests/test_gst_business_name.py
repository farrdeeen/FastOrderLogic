"""A GST buyer is invoiced to the firm, not to the person who ordered.

    python3 backend/tests/test_gst_business_name.py

Zoho puts the customer row's `name` on the invoice as contact_name, so the rule
is: with a GSTIN, that row's name IS the business legal name. There is no extra
column — the person survives on the address row as the delivery contact.

This simulates the live invoice call end to end: a fake DB answers the four
queries _build_document_payload makes and a fake `requests` stands in for Zoho,
recording the contact payload that would have been POSTed. No network, no DB.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# A GST buyer: Ramesh ordered, but M/s Sharma Traders Pvt Ltd is invoiced.
GST_CUSTOMER = {
    "name": "M/s Sharma Traders Private Limited",
    "mobile": "9876543210",
    "email": "ramesh@sharmatraders.in",
    "gst_number": "07AAOCM9338C1Z7",
}
RETAIL_CUSTOMER = {
    "name": "Ramesh Kumar",
    "mobile": "9876543210",
    "email": "ramesh@gmail.com",
    "gst_number": None,
}
ADDRESS = {
    "address_line": "12 Nehru Place, Second Floor",
    "city": "New Delhi",
    "pincode": "110019",
    "state_name": "Delhi",
    "state_code": "DL",
}


class FakeRow:
    """Stands in for a SQLAlchemy Row — ._mapping and attribute access."""

    def __init__(self, d):
        self._mapping = d
        for k, v in d.items():
            setattr(self, k, v)


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def first(self):
        return self._rows[0] if self._rows else None

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._rows[0] if self._rows else None


class FakeDB:
    """Answers the queries _build_document_payload issues, keyed on SQL text."""

    def __init__(self, customer):
        self.customer = customer

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        if "FROM customer" in sql or "FROM offline_customer" in sql:
            return FakeResult([FakeRow(self.customer)])
        if "FROM address" in sql:
            return FakeResult([FakeRow(ADDRESS)])
        if "FROM order_items" in sql:
            return FakeResult([FakeRow({"product_id": 1, "quantity": 1, "unit_price": 2360.0})])
        if "FROM device_transaction" in sql:
            return FakeResult([])
        if "zoho_sku" in sql:
            return FakeResult(["SKU-1"])
        if "SELECT name FROM products" in sql:
            return FakeResult(["GPS Receiver"])
        if "SELECT sku_id FROM products" in sql:
            return FakeResult(["SKU-1"])
        raise AssertionError(f"unexpected query: {sql[:120]}")


class FakeOrder:
    order_id = "05344#05777"
    customer_id = None
    offline_customer_id = 42
    address_id = 7
    delivery_charge = 0
    channel = "offline"
    total_amount = 2360.0


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeRequests:
    """Records what would have gone to Zoho. No contact exists, so it creates."""

    def __init__(self):
        self.created_contact = None

    def get(self, url, headers=None, params=None):
        if "/items" in url:
            return FakeResponse({"code": 0, "items": [{"sku": "SKU-1", "item_id": "i1", "name": "GPS"}]})
        # No existing contact — forces the create path, which is where the
        # name that lands in Zoho is decided.
        return FakeResponse({"code": 0, "contacts": []})

    def post(self, url, headers=None, json=None):
        self.created_contact = json
        return FakeResponse({"code": 0, "contact": {"contact_id": "c1"}})


def _invoice_contact_for(customer):
    """Run the real payload builder and return the contact Zoho would receive."""
    from routes import zoho

    fake = FakeRequests()
    real_requests, real_headers = zoho.requests, zoho.zoho_headers
    zoho.requests = fake
    zoho.zoho_headers = lambda: {}
    try:
        zoho._build_document_payload("05344#05777", FakeOrder(), FakeDB(customer))
    finally:
        zoho.requests, zoho.zoho_headers = real_requests, real_headers
    return fake.created_contact


def test_gst_buyer_is_invoiced_to_the_firm():
    contact = _invoice_contact_for(GST_CUSTOMER)
    assert contact["contact_name"] == "M/s Sharma Traders Private Limited"
    assert contact["gst_treatment"] == "business_gst"
    assert contact["gst_no"] == "07AAOCM9338C1Z7"


def test_retail_buyer_is_still_invoiced_by_their_own_name():
    contact = _invoice_contact_for(RETAIL_CUSTOMER)
    assert contact["contact_name"] == "Ramesh Kumar"
    assert contact["gst_treatment"] == "consumer"
    assert "gst_no" not in contact


def test_ai_order_names_the_firm_but_ships_to_the_person():
    """The AI JSON carries both names; only the customer row takes the firm."""
    from services import ai_order_service as ai

    parsed = ai._validate_order_data({
        "name": "Ramesh Kumar", "mobile": "9876543210", "address": "12 Nehru Place",
        "city": "New Delhi", "state": "Delhi", "pincode": "110019", "sku": "SKU-1",
        "gst_number": "07AAOCM9338C1Z7",
        "business_name": "M/s Sharma Traders Private Limited",
    })
    assert parsed["business_name"] == "M/s Sharma Traders Private Limited"
    # `name` stays the person — it is what goes on the address / courier slip.
    assert parsed["name"] == "Ramesh Kumar"

    writes = []

    class RecordingDB:
        def execute(self, statement, params=None):
            sql = " ".join(str(statement).split())
            writes.append((sql, params))
            return FakeResult([])          # no existing customer → INSERT path

        def flush(self):
            pass

    ai._get_or_create_offline_customer(
        name=parsed["name"], mobile=parsed["mobile"], db=RecordingDB(),
        gst_number=parsed["gst_number"], business_name=parsed["business_name"],
    )
    insert = next(p for sql, p in writes if p and "gst" in (p or {}))
    assert insert["name"] == "M/s Sharma Traders Private Limited"


def test_retail_ai_order_keeps_the_persons_name():
    from services import ai_order_service as ai

    writes = []

    class RecordingDB:
        def execute(self, statement, params=None):
            writes.append(params)
            return FakeResult([])

        def flush(self):
            pass

    ai._get_or_create_offline_customer(
        name="Ramesh Kumar", mobile="9876543210", db=RecordingDB(),
        gst_number="", business_name="",
    )
    insert = next(p for p in writes if p and "gst" in (p or {}))
    assert insert["name"] == "Ramesh Kumar"


if __name__ == "__main__":
    test_gst_buyer_is_invoiced_to_the_firm()
    test_retail_buyer_is_still_invoiced_by_their_own_name()
    test_ai_order_names_the_firm_but_ships_to_the_person()
    test_retail_ai_order_keeps_the_persons_name()
    print("✅ GST invoices name the firm; retail orders keep the person's name")
