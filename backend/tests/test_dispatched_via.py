from services.courier_tracking import dispatched_via


def test_dispatched_via():
    assert dispatched_via("12975410147055", "delhivery") == "Delhivery"
    assert dispatched_via("12975410147044", None) == "Delhivery"
    assert dispatched_via("LUAP1234567890", None) == "Ekart"
    assert dispatched_via("Self Collect", "delhivery") == "Self Pickup"
    assert dispatched_via("slf", "delhivery") == "Self Pickup"
    assert dispatched_via("PORTER", "delhivery") == "Porter"
    assert dispatched_via("DTDC", None) == "DTDC"
    assert dispatched_via("By Hand Pankaj Roy", "delhivery") == "By Hand Pankaj Roy"
    assert dispatched_via("To be assigned", None) is None
    assert dispatched_via(None, "ekart") is None
