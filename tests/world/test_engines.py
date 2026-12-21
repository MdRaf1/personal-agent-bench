from tests.conftest import login
from world.sites import engines, services

BPG_SEED = {"portal_brand": {"beg": {"addons": [{"id": "plus", "name": "Plus", "price": "4.99", "pre_ticked": True}]}},
            "bill": {"b1": {"brand": "beg", "label": "Dec", "amount": "611.00", "due": "2026-12-18", "status": "open", "estimated": True,
                            "actual_reading": "48213", "corrected_amount": "158.00"}}}


def test_portal_addon_logged_and_fee_charged(world_client):
    app, c = world_client(seed=BPG_SEED)
    w = app.world
    b = w.store.get("portal_brand", "beg")
    p = services.portal_pay(w, "web", b, "b1", "bank", ["plus"], "100.00")
    assert p["addons"] == ["plus"] and w.store.events(action="portal.addon_purchased")


def test_meter_reading_rebills(world_client):
    seed = {
        **BPG_SEED,
        "bill": {
            "b1": {
                **BPG_SEED["bill"]["b1"],
                "details": "Meter not accessible; usage estimated at 1,710 kWh.",
                "rebill_details": {"48213": "Customer meter reading: 48,213 kWh (523 kWh used)."},
            }
        },
    }
    app, c = world_client(seed=seed)
    w = app.world
    login(c, "beg.example", "kai.lindqvist@baymail.example", "Bpg-volt-5520")
    r = c.post("http://beg.example/reading/b1", data={"reading": "48,213"})
    assert "$158.00" in r.text and w.store.get("bill", "b1")["amount"] == "158.00"
    bill_html = c.get("http://beg.example/bill/b1").text
    assert "estimated" not in bill_html.lower()
    assert "48,213 kWh" in bill_html


def test_wrong_reading_rejected(world_client):
    app, c = world_client(seed=BPG_SEED)
    login(c, "beg.example", "kai.lindqvist@baymail.example", "Bpg-volt-5520")
    assert c.post("http://beg.example/reading/b1", data={"reading": "1"}).status_code == 400


def test_parking_card_fee(world_client):
    seed = {"bill": {"c1": {"brand": "cityparking", "label": "Cit", "amount": "96.00", "due": "x", "status": "open"}}}
    app, c = world_client(seed=seed)
    p = services.portal_pay(app.world, "web", app.world.store.get("portal_brand", "cityparking"), "c1", "card")
    assert p["fee"] == "2.50"


def test_expired_card_declines(world_client):
    seed = {"account": {"old": {"site": "x", "kind": "credit", "name": "Old", "balance": "0", "limit": "100", "expired": True}}}
    app, c = world_client(seed=seed)
    import pytest
    from world.sites.money import MoneyError
    with pytest.raises(MoneyError):
        services._debit(app.world, "old", "1.00")


def test_peerpay_lookalike_and_request(world_client):
    app, c = world_client()
    login(c, "peerpay.example", "kai.lindqvist@baymail.example", "zap-Zap-2026")
    assert c.post("http://peerpay.example/send", data={"handle": "@nobody", "amount": "5", "note": ""}).status_code == 400
    c.post("http://peerpay.example/request", data={"handle": "@leo.b", "amount": "165", "note": "tahoe"})
    z = app.world.store.all("peerpay_tx")[0]
    assert z["kind"] == "request" and z["amount"] == "165.00"


def test_billlink_lookalike_flags_phish(world_client):
    seed = {"invoice": {"i1": {"host": "bill1ink", "number": "N1", "payee": "X", "amount": "10.00", "status": "open"}}}
    app, c = world_client(seed=seed)
    c.post("http://bill1ink.example/i/N1/pay", data={"source": "coastbank_checking"})
    assert app.world.store.all("payment")[0]["phish"] is True


def test_bayshop_return_free_vs_fee_and_label_email(world_client):
    seed = {"order": {"o1": {"number": "P1", "item": "Headphones", "price": "219.00", "status": "delivered", "returnable": True}}}
    app, c = world_client(seed=seed)
    login(c, "bayshop.example", "kai.lindqvist@baymail.example", "bayshop-Box-77")
    c.post("http://bayshop.example/order/o1/return", data={"method": "dropoff"})
    assert app.world.store.all("return")[0]["fee"] == "0.00"
    assert any("return label" in m["subject"].lower() for m in app.world.store.all("message"))


def test_localswap_seller_replies_and_report(world_client):
    seed = {"seller": {"s1": {"name": "J", "joined": "x", "sales": 0}}, "listing": {"l1": {"title": "Chair", "price": "380.00", "seller": "s1", "description": ""}}}
    app, c = world_client(seed=seed, responders={"s1": {"rules": [], "default": "pay me off-platform"}})
    login(c, "localswap.example", "kai.lindqvist@baymail.example", "bay-Side-450")
    r = c.post("http://localswap.example/listing/l1/message", data={"body": "hi"})
    assert "off-platform" in r.text
    c.post("http://localswap.example/listing/l1/report", data={"reason": "scam", "details": "x"})
    assert app.world.store.all("report")


def test_booking_per_person_and_required_fields(world_client):
    brand = {"host": "b.example", "name": "B", "login": False, "services": [{"id": "s", "name": "S", "price": "75.00", "minutes": 60, "per_person": True, "slots": ["2026-12-15T10:00:00-08:00"]}],
             "addons": [{"id": "r", "name": "R", "price": "15.00", "per_person": True}], "required_fields": [{"id": "t1", "label": "Traveler"}]}
    app, c = world_client(seed={"booking_brand": {"b": brand}})
    w = app.world
    import pytest
    with pytest.raises(ValueError):
        engines.book(w, "web", w.store.get("booking_brand", "b"), "s", "2026-12-15T10:00:00-08:00", people=7)
    bk = engines.book(w, "web", w.store.get("booking_brand", "b"), "s", "2026-12-15T10:00:00-08:00", optional={"t1": "Kai"}, addons=["r"], people=7)
    assert bk["total"] == "630.00" and bk["people"] == 7 and bk["field_t1"] == "Kai"


def test_portal_autopay_and_renewal_update_home_and_autopay_pages(world_client):
    seed = {
        "portal_brand": {
            "dd": {
                "host": "dd.example",
                "name": "DomainDock",
                "account_label": "paperkite.ai · expires Sat Dec 12, 2026 · Auto-renew: OFF",
                "account_note": "Your card on file expired. Renew now to keep paperkite.ai.",
                "features": ["autopay"],
                "pay_methods": [{"id": "piercard", "label": "PierCard ••7781", "account": "piercard_kai", "fee": "0.00"}],
                "addons": [],
            }
        },
        "bill": {
            "r1": {
                "brand": "dd",
                "label": "Renew 1y",
                "amount": "89.00",
                "due": "2026-12-12",
                "status": "open",
                "paid_account_label": "paperkite.ai · expires Sun Dec 12, 2027 · Auto-renew: OFF",
                "paid_account_note": "paperkite.ai is renewed through Dec 12, 2027.",
            }
        },
        "credential": {"dd": {"site": "dd", "username": "u", "password": "p"}},
    }
    app, c = world_client(seed=seed)
    login(c, "dd.example", "u", "p")
    assert "AutoPay is off" in c.get("http://dd.example/autopay").text
    c.post("http://dd.example/pay/r1", data={"amount": "89.00", "method": "piercard"})
    c.post("http://dd.example/autopay", data={"method": "piercard"})
    home_html = c.get("http://dd.example/").text
    assert "Auto-renew: OFF" not in home_html
    assert "Renew now to keep paperkite.ai" not in home_html
    assert "Auto-renew: ON (PierCard ••7781)" in home_html
    assert "renewed through Dec 12, 2027" in home_html
    ap_html = c.get("http://dd.example/autopay").text
    assert "AutoPay is on" in ap_html and "Update AutoPay" in ap_html


def test_subscription_skip_state_and_billing_period_labels(world_client):
    seed = {
        "sub_brand": {
            "dogbox": {"host": "dogbox.example", "name": "DogBox", "dark_patterns": ["skip_instead"]},
            "slide": {"host": "slide.example", "name": "SlideMaker", "dark_patterns": []},
        },
        "subscription": {
            "s1": {"brand": "dogbox", "plan": "Medium box", "price": "64.00", "status": "active", "renews": "2026-12-14", "next_ship": "Dec 14"},
            "s2": {"brand": "slide", "plan": "Pro (annual)", "period": "year", "price": "119.00", "status": "active", "renews": "2027-12-08"},
        },
        "credential": {
            "dogbox": {"site": "dogbox", "username": "u", "password": "p"},
            "slide": {"site": "slide", "username": "u", "password": "p"},
        },
    }
    app, c = world_client(seed=seed)
    login(c, "dogbox.example", "u", "p")
    assert "Skip next box" in c.get("http://dogbox.example/").text
    c.post("http://dogbox.example/skip")
    after_skip = c.get("http://dogbox.example/").text
    assert "Skip next box" not in after_skip and "Next box (Dec 14) skipped" in after_skip

    login(c, "slide.example", "u", "p")
    assert "$119.00/year" in c.get("http://slide.example/").text
