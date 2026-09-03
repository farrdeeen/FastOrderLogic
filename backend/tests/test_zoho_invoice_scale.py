"""Self-check for the bulk-batch invoice per-item price override maths.

_line_rate_ex_gst() decides one invoice line's GST-exclusive rate: the
order's own pricing (unit_price + delivery folded in, divided by 1.18) by
default, or an operator-entered override taken exactly as typed — already
GST-exclusive, to match how a purchase order is quoted — when one was set
for that product. Pure function, no DB/Zoho — run directly with
`python3 tests/test_zoho_invoice_scale.py`.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routes.zoho import _line_rate_ex_gst


def demo():
    # No override -> order's own unit_price + delivery, divided by 1.18 same
    # as the single-order Invoice button.
    assert abs(_line_rate_ex_gst(118.0, 0.0, None) - 100.0) < 1e-9
    assert abs(_line_rate_ex_gst(100.0, 18.0, None) - 100.0) < 1e-9

    # Override -> billed exactly as typed (GST-exclusive), no /1.18, delivery
    # ignored entirely.
    assert abs(_line_rate_ex_gst(100.0, 50.0, 236.0) - 236.0) < 1e-9

    # Override of 0 is a real instruction (bill nothing for this line), not
    # "no override" — must not fall back to the order's own pricing.
    assert _line_rate_ex_gst(100.0, 0.0, 0.0) == 0.0

    print("ok")


if __name__ == "__main__":
    demo()
