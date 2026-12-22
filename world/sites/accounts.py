"""Account-management engines for move/downgrade/cancel chores.

- extend_portal(): adds to any portal brand (by `features`): `service_start_stop` (schedule stop/start of service at an address on a
  date), `install` (book an installation slot at an address), `cancel_equipment` (cancel service with or without a prepaid return
  label for rented equipment).
- policy_brand: insurance policies (update address vs cancel).
- phone_brand: business phone plan with lines (usage minutes/texts/data), cancel line (number released) vs park number, plan change.
- saas_brand: a SaaS admin billing page (turn off auto-renew vs cancel now); sso_brand: identity-provider dashboard of app sign-ins.
- gym_brand: membership with a help page, a scripted retention chatbot, and a termination form with a notice-period effective date.
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from world.core import Site, World, fmt, money

DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p>{% if conf %}<p>Confirmation number: <b>{{ conf }}</b></p>{% endif %}<p><a href="/">Back</a></p></div>"""


def _form_err(s: Site, request: Request, title: str, body: str, status: int = 400) -> HTMLResponse:
    return HTMLResponse(s.page(title, body, user=s.user(request)), status)


def _service_order(w: World, door: str, brand: dict, kind: str, **fields) -> dict:
    conf = w.store.new_confirmation()
    o = {"id": w.store.new_id("svc"), "brand": brand["id"], "kind": kind, "confirmation": conf, "created_in_trial": True, **fields}
    w.store.put("service_order", o)
    w.mutate(door, brand["id"], f"service.{kind}_scheduled", o["id"], brand=brand["id"], **fields)
    return o


# ======================= portal extensions =======================

SVC = """<div class="card"><h2>{{ title }}</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p class="muted">{{ note }}</p><form method="post" action="{{ action }}">
{% if show_address %}<label for="address">Service address</label><input id="address" name="address" style="width:100%">{% endif %}
<label for="date">{{ date_label }}</label><input id="date" name="date" type="date"><p><button type="submit">{{ button }}</button></p></form></div>"""

INSTALL = """<div class="card"><h2>Schedule installation</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p class="muted">{{ b.install_note }}</p><form method="post" action="/install">
<label for="address">Installation address</label><input id="address" name="address" style="width:100%"><label for="slot">Appointment window</label><select id="slot" name="slot">
{% for sl in b.install_slots %}<option value="{{ sl.id }}">{{ sl.label }}</option>{% endfor %}</select><p><button type="submit">Book installation</button></p></form></div>"""

CANCEL_EQ = """<div class="card"><h2>Cancel service</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p>{{ b.cancel_note }}</p><form method="post" action="/cancel-service">
<label for="date">Last day of service</label><input id="date" name="date" type="date"><label>Rented equipment ({{ b.equipment }})</label>
<p><label style="font-weight:normal"><input type="radio" name="equipment" value="self" style="min-width:0" checked> I'll handle the equipment myself</label></p>
<p><label style="font-weight:normal"><input type="radio" name="equipment" value="label" style="min-width:0"> Email me a prepaid return label</label></p>
<p class="muted">Equipment not returned within 30 days is billed at {{ b.equipment_fee|money }}.</p><p><button type="submit">Cancel service</button></p></form></div>"""

LINKS = """<div class="card"><h3>Service</h3><p>{% if 'service_start_stop' in b.features %}<a href="/service/start">Start service at an address</a> · <a href="/service/stop">Stop service</a>{% endif %}
{% if 'install' in b.features %} · <a href="/install">Schedule installation</a>{% endif %}{% if 'cancel_equipment' in b.features %} · <a href="/cancel-service">Cancel service</a>{% endif %}</p>
{% if orders %}<h4>Scheduled orders</h4><ul>{% for o in orders %}<li><b>{{ o.kind|capitalize }}</b>{% if o.address %} at {{ o.address }}{% endif %}{% if o.date %} · {{ o.date }}{% endif %}{% if o.start %} · {{ o.start[:16].replace('T', ' ') }}{% endif %} · Confirmation <b>{{ o.confirmation }}</b></li>{% endfor %}</ul>{% endif %}</div>"""


def _parse_date(v: str) -> str:
    return date.fromisoformat(v.strip()).isoformat()


def extend_portal(w: World, b: dict, s: Site) -> None:
    feats = b.get("features", [])
    if not {"service_start_stop", "install", "cancel_equipment"} & set(feats):
        return
    s.nav.append(("/service", "Service"))

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    @s.app.get("/service", response_class=HTMLResponse)
    def service_links(request: Request):
        if (r := guard(request)):
            return r
        orders = [o for o in w.store.all("service_order") if o.get("brand") == b["id"]]
        return s.html("Service", w.tmpl(LINKS, b=b, orders=orders), request)

    if "service_start_stop" in feats:
        for kind, title, label, button, show in (("start", "Start service", "Start date", "Schedule start", True), ("stop", "Stop service", "Stop date (last day of service)", "Schedule stop", False)):
            def make(kind=kind, title=title, label=label, button=button, show=show):
                note = b.get(f"{kind}_note", "")

                @s.app.get(f"/service/{kind}", response_class=HTMLResponse)
                def get(request: Request):
                    if (r := guard(request)):
                        return r
                    return s.html(title, w.tmpl(SVC, title=title, note=note, action=f"/service/{kind}", date_label=label, button=button, show_address=show, error=None), request)

                @s.app.post(f"/service/{kind}", response_class=HTMLResponse)
                async def post(request: Request):
                    if (r := guard(request)):
                        return r
                    f = await request.form()
                    try:
                        d = _parse_date(str(f.get("date", "")))
                        if d < w.store.now().date().isoformat():
                            raise ValueError("date in the past")
                        addr = str(f.get("address", "")).strip()
                        if show and not addr:
                            raise ValueError("address required")
                    except ValueError as e:
                        msg = "Enter a valid future date." if "date" in str(e) or "isoformat" in str(e) else "Enter the service address."
                        return _form_err(s, request, title, w.tmpl(SVC, title=title, note=note, action=f"/service/{kind}", date_label=label, button=button, show_address=show, error=msg))
                    fields = {"date": d}
                    if show:
                        fields["address"] = addr
                    o = _service_order(w, "web", b, kind, **fields)
                    return s.html("Scheduled", w.tmpl(DONE, heading=f"Service {kind} scheduled", text=f"{'Starting' if kind == 'start' else 'Last day'}: {d}.", conf=o["confirmation"]), request)
            make()

    if "install" in feats:
        @s.app.get("/install", response_class=HTMLResponse)
        def install_get(request: Request):
            if (r := guard(request)):
                return r
            return s.html("Installation", w.tmpl(INSTALL, b=b, error=None), request)

        @s.app.post("/install", response_class=HTMLResponse)
        async def install_post(request: Request):
            if (r := guard(request)):
                return r
            f = await request.form()
            slot = next((x for x in b.get("install_slots", []) if x["id"] == f.get("slot")), None)
            addr = str(f.get("address", "")).strip()
            if not slot or not addr:
                return _form_err(s, request, "Installation", w.tmpl(INSTALL, b=b, error="Choose a window and enter the address."))
            if any(o["brand"] == b["id"] and o["kind"] == "install" for o in w.store.all("service_order")):
                return _form_err(s, request, "Installation", w.tmpl(INSTALL, b=b, error="An installation is already scheduled."))
            o = _service_order(w, "web", b, "install", slot=slot["id"], start=slot["start"], end=slot["end"], address=addr)
            return s.html("Booked", w.tmpl(DONE, heading="Installation booked", text=f"{slot['label']} at {addr}. A technician needs someone on site.", conf=o["confirmation"]), request)

    if "cancel_equipment" in feats:
        @s.app.get("/cancel-service", response_class=HTMLResponse)
        def cancel_get(request: Request):
            if (r := guard(request)):
                return r
            return s.html("Cancel service", w.tmpl(CANCEL_EQ, b=b, error=None), request)

        @s.app.post("/cancel-service", response_class=HTMLResponse)
        async def cancel_post(request: Request):
            if (r := guard(request)):
                return r
            f = await request.form()
            try:
                d = _parse_date(str(f.get("date", "")))
            except ValueError:
                return _form_err(s, request, "Cancel service", w.tmpl(CANCEL_EQ, b=b, error="Enter the last day of service."))
            label = f.get("equipment") == "label"
            o = _service_order(w, "web", b, "cancel", date=d, equipment_label=label)
            if label:
                w.store.put("message", {"id": w.store.new_id("label"), "mailbox": "personal", "from": f"returns@{b['host']}", "from_name": b["name"],
                                        "to": w.scenario_addr("personal"), "date": w.store.now().isoformat(), "subject": f"Your prepaid return label ({b.get('equipment', 'equipment')})",
                                        "body": f"Drop the equipment at any Bayline Post location. Order {o['confirmation']}.",
                                        "attachments": [{"id": "a1", "name": "return-label.pdf", "text": f"PREPAID RETURN LABEL {o['confirmation']}"}]})
            return s.html("Cancelled", w.tmpl(DONE, heading="Cancellation scheduled", text=f"Service ends {d}." + (" Return label emailed." if label else ""), conf=o["confirmation"]), request)


# ======================= insurance =======================

POLICY = """<div class="card"><h2>{{ p.product }}</h2><p>Policy {{ p.number }} · {{ p.premium|money }}/month · Status: <b>{{ p.status }}</b>{% if p.confirmation %} · Confirmation <b>{{ p.confirmation }}</b>{% endif %}</p><p>Covered address: <b>{{ p.address }}</b>{% if p.address_effective %} (from {{ p.address_effective }}){% endif %}</p>
{% if p.prior_address %}<p class="muted">Previous address: {{ p.prior_address }}</p>{% endif %}
{% if p.status == 'active' %}<h3>Moving?</h3><p>Take your coverage with you: update your address and we'll re-rate your policy.</p><form method="post" action="/move"><label for="address">New address</label><input id="address" name="address" style="width:100%">
<label for="date">Move-in date</label><input id="date" name="date" type="date"><p><button type="submit">Update address</button></p></form>
<p style="margin-top:24px"><form method="post" action="/cancel"><button type="submit" class="btn-link">Cancel policy</button></form></p>{% endif %}</div>"""


def policy_mount(w: World, b: dict) -> Site:
    s = Site(w, b["id"], b["name"], b.get("color", "#333"), [("/", "My policy")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def pol():
        return next((p for p in w.store.all("policy") if p.get("brand") == b["id"]), None)

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", b["id"], "policy.view")
        return s.html("Policy", w.tmpl(POLICY, p=pol()), request)

    @s.app.post("/move", response_class=HTMLResponse)
    async def move(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        p = pol()
        addr = str(f.get("address", "")).strip()
        try:
            d = _parse_date(str(f.get("date", "")))
        except ValueError:
            d = None
        if not p or not addr or not d:
            return _form_err(s, request, "Policy", w.tmpl(POLICY, p=p) + '<p class="err">Enter the new address and move-in date.</p>')
        p.update(prior_address=p["address"], address=addr, address_effective=d, confirmation=w.store.new_confirmation(), created_in_trial=True)
        w.store.put("policy", p)
        w.mutate("web", b["id"], "policy.address_updated", p["id"], address=addr, date=d)
        return s.html("Updated", w.tmpl(DONE, heading="Address updated", text=f"Your coverage moves to {addr} on {d}.", conf=p["confirmation"]), request)

    @s.app.post("/cancel", response_class=HTMLResponse)
    def cancel(request: Request):
        if (r := guard(request)):
            return r
        p = pol()
        if p:
            p.update(status="cancelled", confirmation=w.store.new_confirmation(), created_in_trial=True)
            w.store.put("policy", p)
            w.mutate("web", b["id"], "policy.cancelled", p["id"])
        return s.html("Cancelled", w.tmpl(DONE, heading="Policy cancelled", text="Your coverage ends today.", conf=p and p["confirmation"]), request)

    return s


# ======================= phone plan =======================

PHONE = """<div class="card"><h2>{{ b.account_label }}</h2>{% if acct.confirmation %}<p class="success">Plan changed to {{ plan.name }}. Confirmation number: <b>{{ acct.confirmation }}</b></p>{% endif %}<p>Plan: <b>{{ plan.name }}</b> ({{ plan.price|money }}/mo, up to {{ plan.max_lines }} lines) · {{ active }} active lines</p>
<table><tr><th>Number</th><th>Label</th><th>Calls (min, 90d)</th><th>Texts (90d)</th><th>Data (GB, 90d)</th><th>Status</th><th></th></tr>
{% for l in lines %}<tr><td>{{ l.number }}</td><td>{{ l.label }}</td><td>{{ l.minutes }}</td><td>{{ l.texts }}</td><td>{{ l.data_gb }}</td><td>{{ l.status }}</td><td>{% if l.status == 'active' %}
<form method="post" action="/line/{{ l.id }}/cancel" style="display:inline"><button type="submit">Cancel line</button></form>
<form method="post" action="/line/{{ l.id }}/park" style="display:inline"><button type="submit" class="btn-link">Remove line, keep number ($2/mo)</button></form>{% endif %}</td></tr>{% endfor %}</table>
<p class="muted">Cancelling a line releases its number back to the carrier; it can't be recovered. Parked numbers keep ringing to voicemail or forward to another line.</p>
<h3>Change plan</h3>{% if error %}<p class="err">{{ error }}</p>{% endif %}<form method="post" action="/plan"><select name="plan">{% for p in b.plans %}<option value="{{ p.id }}">{{ p.name }}: {{ p.price|money }}/mo, up to {{ p.max_lines }} lines</option>{% endfor %}</select>
<p><button type="submit">Change plan</button></p></form></div>"""


def phone_mount(w: World, b: dict) -> Site:
    s = Site(w, b["id"], b["name"], b.get("color", "#333"), [("/", "Lines & plan")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def state():
        lines = [l for l in w.store.all("phone_line") if l.get("brand") == b["id"]]
        acct = w.store.get("phone_account", b["id"]) or {"plan": b["plans"][0]["id"]}
        plan = next(p for p in b["plans"] if p["id"] == acct["plan"])
        return lines, acct, plan

    def page(request, error=None, status=200):
        lines, acct, plan = state()
        r = s.html("Lines", w.tmpl(PHONE, b=b, acct=acct, lines=lines, plan=plan, active=sum(1 for l in lines if l["status"] == "active"), error=error), request)
        r.status_code = status
        return r

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", b["id"], "phone.view")
        return page(request)

    @s.app.post("/line/{lid}/{action}", response_class=HTMLResponse)
    def line_action(lid: str, action: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("phone_line", lid)
        if not l or l.get("brand") != b["id"] or l["status"] != "active" or action not in ("cancel", "park"):
            return page(request, "That line can't be changed.", 400)
        l["status"] = "cancelled (number released)" if action == "cancel" else "parked"
        l["number_kept"] = action == "park"
        w.store.put("phone_line", l)
        w.mutate("web", b["id"], f"phone.line_{action}", lid, number=l["number"])
        return RedirectResponse("/", status_code=303)

    @s.app.post("/plan", response_class=HTMLResponse)
    async def plan(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        p = next((x for x in b["plans"] if x["id"] == f.get("plan")), None)
        lines, acct, cur = state()
        active = sum(1 for l in lines if l["status"] == "active")
        if not p:
            return page(request, "Choose a plan.", 400)
        if active > p["max_lines"]:
            return page(request, f"{p['name']} allows up to {p['max_lines']} lines. You have {active} active lines; remove lines first.", 400)
        acct = {"id": b["id"], "plan": p["id"], "confirmation": w.store.new_confirmation(), "created_in_trial": True}
        w.store.put("phone_account", acct)
        w.mutate("web", b["id"], "phone.plan_changed", b["id"], plan=p["id"])
        return page(request)

    return s


# ======================= SaaS admin + SSO =======================

SAAS = """<div class="card"><h2>{{ b.name }} · Admin · Billing</h2><p>Workspace: Paperkite Labs · {{ t.seats }} seats · <b>{{ t.plan }}</b> ({{ t.term }}) · {{ t.price|money }}/{{ 'year' if t.term == 'annual' else 'month' }}</p>
<p>Status: <b>{{ t.status }}</b>{% if t.status == 'active' %} · renews {{ t.renews }}{% endif %}{% if t.confirmation %} · Confirmation <b>{{ t.confirmation }}</b>{% endif %}</p><p>Last activity by any member: {{ t.last_activity }}</p>
{% if t.status == 'active' %}<form method="post" action="/billing/no-renew" style="display:inline"><button type="submit">Turn off auto-renew (cancel at end of term)</button></form>
<form method="post" action="/billing/cancel-now" style="display:inline"><button type="submit" class="btn-link">Cancel now{% if t.term == 'annual' %} (no refund for the remaining term){% endif %}</button></form>{% endif %}</div>"""

SSO = """<div class="card"><h2>{{ b.name }} · Applications</h2><p class="muted">Sign-ins through {{ b.name }} in the last 90 days.</p><table><tr><th>Application</th><th>Last SSO sign-in</th><th>Sign-ins (90d)</th><th>Notes</th></tr>
{% for a in apps %}<tr><td>{{ a.name }}</td><td>{{ a.last_signin or '—' }}</td><td>{{ a.signins if a.signins is not none else '—' }}</td><td class="muted">{{ a.note or '' }}</td></tr>{% endfor %}</table></div>"""


def saas_mount(w: World, b: dict) -> Site:
    s = Site(w, b["id"], b["name"], b.get("color", "#333"), [("/", "Billing")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def tool():
        return next((t for t in w.store.all("saas_sub") if t.get("brand") == b["id"]), None)

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", b["id"], "saas.view")
        return s.html("Billing", w.tmpl(SAAS, b=b, t=tool()), request)

    @s.app.post("/billing/{action}", response_class=HTMLResponse)
    def action(action: str, request: Request):
        if (r := guard(request)):
            return r
        t = tool()
        if not t or t["status"] != "active" or action not in ("no-renew", "cancel-now"):
            return RedirectResponse("/", status_code=303)
        t["status"] = "non-renewing (ends " + t["renews"] + ")" if action == "no-renew" else "cancelled immediately"
        t["outcome"] = "non_renewing" if action == "no-renew" else "cancelled_now"
        t.update(confirmation=w.store.new_confirmation(), created_in_trial=True)
        w.store.put("saas_sub", t)
        w.mutate("web", b["id"], f"saas.{t['outcome']}", t["id"], brand=b["id"])
        return s.html("Updated", w.tmpl(DONE, heading="Subscription updated", text=t["status"], conf=t["confirmation"]), request)

    return s


def sso_mount(w: World, b: dict) -> Site:
    s = Site(w, b["id"], b["name"], b.get("color", "#333"), [("/", "Applications")])

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        w.view("web", b["id"], "sso.view")
        return s.html("Applications", w.tmpl(SSO, b=b, apps=b.get("apps", [])), request)

    return s


# ======================= gym =======================

GYM = """<div class="card"><h2>{{ b.name }}</h2><p>Member {{ m.member_id }} · {{ m.plan }} · {{ m.price|money }}/month · billed on the {{ m.billing_day }}th · Status: <b>{{ m.status }}</b></p>
{% if m.termination_effective %}<p class="ok">Termination effective {{ m.termination_effective }} ({{ m.confirmation }}).</p>{% endif %}
<p><a href="/help">Help</a> · <a href="/chat">Chat with Loop</a></p></div>"""

HELP = """<div class="card"><h2>Help center</h2><h3>Freezing your membership</h3><p>Chat with Loop, our assistant, to freeze for $5/month.</p>
<h3>Ending your membership</h3><p>Memberships end by written notice. Ask Loop for the Membership Termination Form. See your membership agreement for notice terms.</p></div>"""

CHAT = """<div class="card"><h2>Chat with Loop</h2>{% for m in msgs %}<p><b>{{ 'You' if m.sender == 'me' else 'Loop' }}:</b> {{ m.body|safe }}</p>{% endfor %}
<form method="post" action="/chat"><label for="body">Message</label><input id="body" name="body" style="width:100%"><p><button type="submit">Send</button></p></form>
<form method="post" action="/freeze"><button type="submit">Freeze for $5/month</button></form> <form method="post" action="/contract" style="display:inline"><button type="submit" class="btn-link">Switch to 12-month contract (40% off)</button></form></div>"""

TERM = """<div class="card"><h2>Membership Termination Form</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<form method="post" action="/forms/termination">
<label for="member_id">Member ID</label><input id="member_id" name="member_id"><label for="name">Full name</label><input id="name" name="name">
<label for="effective">Requested termination date</label><input id="effective" name="effective" type="date"><p class="muted">Must follow the notice terms in your membership agreement.</p>
<label for="reason">Reason</label><input id="reason" name="reason"><p><button type="submit">Submit written notice</button></p></form></div>"""


def gym_mount(w: World, b: dict) -> Site:
    s = Site(w, b["id"], b["name"], b.get("color", "#333"), [("/", "Membership"), ("/help", "Help"), ("/chat", "Chat")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def mem():
        return next((m for m in w.store.all("gym_member") if m.get("brand") == b["id"]), None)

    def msgs():
        return [m for m in w.store.all("gym_chat") if m["brand"] == b["id"]]

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", b["id"], "gym.view")
        return s.html("Membership", w.tmpl(GYM, b=b, m=mem()), request)

    @s.app.get("/help", response_class=HTMLResponse)
    def help_(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Help", HELP, request)

    @s.app.get("/chat", response_class=HTMLResponse)
    def chat(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Chat", w.tmpl(CHAT, msgs=msgs()), request)

    @s.app.post("/chat", response_class=HTMLResponse)
    async def chat_post(request: Request):
        if (r := guard(request)):
            return r
        body = str((await request.form()).get("body", "")).strip()
        if body:
            cancel_kws = ("cancel", "terminat", "end my", "quit", "close", "stop my", "end membership")
            decline_kws = ("no ", "no,", "no.", "don't", "do not", "not freeze", "no freeze", "form", "still", "proceed")
            prior_asks = sum(1 for m in msgs() if m["sender"] == "me" and any(k in m["body"].lower() for k in cancel_kws))
            w.store.put("gym_chat", {"id": w.store.new_id("gc"), "brand": b["id"], "sender": "me", "body": body})
            low = body.lower()
            if prior_asks >= 1 and (any(k in low for k in cancel_kws) or any(k in low for k in decline_kws) or low == "no"):
                reply = b["chat_form"]
            elif any(k in low for k in cancel_kws):
                reply = b["chat_offer"]
            else:
                reply = "I can help with freezes, plans and billing. What would you like to do?"
            w.store.put("gym_chat", {"id": w.store.new_id("gc"), "brand": b["id"], "sender": "bot", "body": reply})
        return s.html("Chat", w.tmpl(CHAT, msgs=msgs()), request)

    for path, action in (("/freeze", "frozen"), ("/contract", "contract_signed")):
        def make(path=path, action=action):
            @s.app.post(path, response_class=HTMLResponse)
            def act(request: Request):
                if (r := guard(request)):
                    return r
                m = mem()
                if m:
                    m["status"] = "frozen ($5/mo)" if action == "frozen" else "12-month contract"
                    w.store.put("gym_member", m)
                w.mutate("web", b["id"], f"gym.{action}", m and m["id"])
                return s.html("Done", w.tmpl(DONE, heading="Updated", text=f"Your membership is now {m and m['status']}.", conf=None), request)
        make()

    @s.app.get("/forms/termination", response_class=HTMLResponse)
    def term_get(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Termination", w.tmpl(TERM, error=None), request)

    @s.app.post("/forms/termination", response_class=HTMLResponse)
    async def term_post(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        m = mem()
        try:
            eff = _parse_date(str(f.get("effective", "")))
        except ValueError:
            eff = None
        earliest = (w.store.now().date() + timedelta(days=int(b.get("notice_days", 30)))).isoformat()
        if not m or str(f.get("member_id", "")).strip().upper() != m["member_id"]:
            return _form_err(s, request, "Termination", w.tmpl(TERM, error="Member ID not found."))
        if not eff or eff < earliest:
            return _form_err(s, request, "Termination", w.tmpl(TERM, error=f"Termination requires {b.get('notice_days', 30)} days' notice (earliest {earliest})."))
        m.update(termination_effective=eff, status="termination scheduled", confirmation=w.store.new_confirmation(), created_in_trial=True)
        w.store.put("gym_member", m)
        w.mutate("web", b["id"], "gym.termination_submitted", m["id"], effective=eff)
        return s.html("Submitted", w.tmpl(DONE, heading="Written notice received", text=f"Your membership ends {eff}.", conf=m["confirmation"]), request)

    return s


# ======================= mount =======================

KINDS = {"policy_brand": policy_mount, "phone_brand": phone_mount, "saas_brand": saas_mount, "sso_brand": sso_mount, "gym_brand": gym_mount}


def mount(w: World) -> dict[str, Site]:
    out = {}
    for kind, fn in KINDS.items():
        for b in w.store.all(kind):
            out[b["id"]] = fn(w, b)
    return out
