"""The cart summary ends with code-owned options: 1 place, 2 items wrong, 3 address only."""
from services import menu_service as ms

SUMMARY = ("Aapka order hai:\n\n1️⃣ *Raivens GPS* — ₹2,950\n2️⃣ *DaSh Antenna* — ₹660\n\nTotal: ₹3,700\n\n"
           "Aapka order isi address par bhej dun?\n714, Nehru Place, 110019\n\n1️⃣ Haan ✅\n2️⃣ Address change karna hai ❌")


def test_order_confirm_menu():
    text, meta = ms.build_order_confirm_menu(SUMMARY, "hi")
    assert "Raivens" in text and text.count("₹") == 3          # item lines survive
    assert text.endswith("3️⃣ Address change karna hai 🏠") and text.count("Haan") == 1
    for reply, key in [("1", "1"), ("haan", "1"), ("Nhi", "2"), ("2️⃣", "2"), ("3", "3"),
                       ("address change karna hai", "3")]:
        assert ms.parse_menu_choice(reply, meta)["_key"] == key, reply
    assert "items" in meta["menu_options"]["2"]["rewrite"]
