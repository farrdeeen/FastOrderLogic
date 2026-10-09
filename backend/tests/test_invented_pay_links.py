"""
tests/test_invented_pay_links.py
────────────────────────────────
A payment link in a bot reply must be one the model was GIVEN. Live replies sent
`rzp.io/l/your_payment_link` to 36 customers in a month; the guard drops any
payment-domain URL that is not in the inputs, and leaves every other link alone.

Run:  backend$ venv/bin/python tests/test_invented_pay_links.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.ai_service import _drop_invented_pay_links as guard  # noqa: E402

FACT = "- HAS A PENDING ORDER 06106#07851 (payment pending). Payment link for this order: https://rzp.io/rzp/fDUeyws"

# Invented link → its line goes, the rest of the reply stays.
out = guard("Aapka payment pending hai.\nPayment link yahan hai: [Pay Now](https://rzp.io/l/your_payment_link)\n"
            "Kya aur madad chahiye?", FACT)
assert "rzp.io" not in out and "Aapka payment pending hai." in out and "Kya aur madad" in out, out

# Real link (given in the facts) survives, even with trailing punctuation / no www differences.
real = "Yahan pay karein: https://rzp.io/rzp/fDUeyws."
assert guard(real, FACT) == real

# A real link seen earlier in the chat history counts as given.
assert guard("Link: https://rzp.io/rzp/abc123", "no facts", "earlier msg https://rzp.io/rzp/abc123") \
    == "Link: https://rzp.io/rzp/abc123"

# One-line reply that is mostly the fake link → strip the URL, never return empty.
out = guard("Payment link: https://razorpay.com/payment-link/fake", "")
assert out and "razorpay.com" not in out, out

# Non-payment links are never touched, even when absent from the inputs.
other = "Catalogue: https://mtm-store.com/shop\nTrack: https://www.delhivery.com/track-v2/package/1"
assert guard(other, "") == other

print("ok")
