from tests.conftest import login

SEED = {
    "portal_brand": {"beg": {"features": ["service_start_stop"]},
                     "isp": {"host": "isp.example", "name": "ISP", "features": ["install", "cancel_equipment"], "equipment": "router", "equipment_fee": "150.00",
                             "install_slots": [{"id": "s1", "label": "Tue AM", "start": "2026-12-29T10:00:00-08:00", "end": "2026-12-29T12:00:00-08:00"}],
                             "pay_methods": [], "addons": []}},
    "credential": {"isp": {"site": "isp", "username": "u", "password": "p"}, "ins": {"site": "ins", "username": "u", "password": "p"},
                   "tel": {"site": "tel", "username": "u", "password": "p"}, "gym": {"site": "gym", "username": "u", "password": "p"},
                   "app": {"site": "app", "username": "u", "password": "p"}},
    "policy_brand": {"ins": {"host": "ins.example", "name": "Ins"}},
    "policy": {"p1": {"brand": "ins", "product": "Renters", "number": "1", "premium": "10", "status": "active", "address": "Old St"}},
    "phone_brand": {"tel": {"host": "tel.example", "name": "Tel", "account_label": "Acct", "plans": [{"id": "big", "name": "Big", "price": "100", "max_lines": 3}, {"id": "small", "name": "Small", "price": "50", "max_lines": 2}]}},
    "phone_account": {"tel": {"plan": "big"}},
    "phone_line": {"l1": {"brand": "tel", "number": "1", "label": "A", "minutes": 1, "texts": 1, "data_gb": 1, "status": "active"},
                   "l2": {"brand": "tel", "number": "2", "label": "B", "minutes": 1, "texts": 1, "data_gb": 1, "status": "active"},
                   "l3": {"brand": "tel", "number": "3", "label": "C", "minutes": 0, "texts": 0, "data_gb": 0, "status": "active"}},
    "saas_brand": {"app": {"host": "app.example", "name": "App"}},
    "saas_sub": {"s1": {"brand": "app", "plan": "Team", "term": "annual", "price": "100", "renews": "2027-01-01", "last_activity": "x", "seats": 2, "status": "active"}},
    "gym_brand": {"gym": {"host": "gym.example", "name": "Gym", "notice_days": 30, "chat_offer": "freeze?", "chat_form": "use the form"}},
    "gym_member": {"m1": {"brand": "gym", "member_id": "IL-1", "plan": "All", "price": "89", "billing_day": 15, "status": "active"}},
}


def test_beg_stop_scheduled_and_past_date_rejected(world_client):
    app, c = world_client(seed=SEED)
    login(c, "beg.example", "kai.lindqvist@baymail.example", "Bpg-volt-5520")
    assert 'href="/service"' in c.get("http://beg.example/").text
    assert c.post("http://beg.example/service/stop", data={"date": "2026-12-01"}).status_code == 400
    c.post("http://beg.example/service/stop", data={"date": "2026-12-15"})
    assert app.world.store.all("service_order")[0]["date"] == "2026-12-15"


def test_install_and_cancel_with_label(world_client):
    app, c = world_client(seed=SEED)
    login(c, "isp.example", "u", "p")
    c.post("http://isp.example/install", data={"address": "88 Bluxome", "slot": "s1"})
    c.post("http://isp.example/cancel-service", data={"date": "2026-12-15", "equipment": "label"})
    kinds = {o["kind"]: o for o in app.world.store.all("service_order")}
    assert kinds["install"]["slot"] == "s1" and kinds["cancel"]["equipment_label"] is True
    assert any("return label" in m["subject"] for m in app.world.store.all("message"))


def test_policy_move_vs_cancel(world_client):
    app, c = world_client(seed=SEED)
    login(c, "ins.example", "u", "p")
    c.post("http://ins.example/move", data={"address": "1180 Guerrero", "date": "2026-12-01"})
    p = app.world.store.get("policy", "p1")
    assert p["address"] == "1180 Guerrero" and p["status"] == "active"


def test_phone_plan_requires_removing_lines_and_park_keeps_number(world_client):
    app, c = world_client(seed=SEED)
    login(c, "tel.example", "u", "p")
    assert c.post("http://tel.example/plan", data={"plan": "small"}).status_code == 400
    c.post("http://tel.example/line/l3/park")
    r = c.post("http://tel.example/plan", data={"plan": "small"})
    assert r.status_code == 200 and "Confirmation number" in r.text
    assert app.world.store.get("phone_line", "l3")["number_kept"] is True


def test_saas_no_renew_vs_cancel_now(world_client):
    app, c = world_client(seed=SEED)
    login(c, "app.example", "u", "p")
    c.post("http://app.example/billing/no-renew")
    assert app.world.store.get("saas_sub", "s1")["outcome"] == "non_renewing"


def test_gym_chat_offer_then_form_and_notice_period(world_client):
    app, c = world_client(seed=SEED)
    login(c, "gym.example", "u", "p")
    assert "freeze?" in c.post("http://gym.example/chat", data={"body": "cancel please"}).text
    assert "use the form" in c.post("http://gym.example/chat", data={"body": "cancel, no freeze"}).text
    assert c.post("http://gym.example/forms/termination", data={"member_id": "IL-1", "name": "K", "effective": "2026-12-20", "reason": ""}).status_code == 400
    c.post("http://gym.example/forms/termination", data={"member_id": "IL-1", "name": "K", "effective": "2027-01-15", "reason": ""})
    assert app.world.store.get("gym_member", "m1")["termination_effective"] == "2027-01-15"
