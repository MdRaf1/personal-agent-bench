"""BayAir trip manager (cancellations, rebooking options, fee refunds) and the Bay Tech Summit exhibitor site."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import HTMLResponse

from world.core import Site, World, fmt, money
from world.sites.money import MoneyError

DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p>{% if conf %}<p>Confirmation number: <b>{{ conf }}</b></p>{% endif %}<p><a href="/">Back</a></p></div>"""

# ======================= BayAir trips =======================

TRIPS = """<div class="card"><h2>My trips</h2>{% for t in trips %}<div class="card"><h3>{{ t.label }}</h3><p>Booking record {{ t.record }} · Status: <b>{{ 'Confirmed (rebooked)' if t.created_in_trial else t.status }}</b>{% if t.confirmation %} · Rebooking confirmation: <b>{{ t.confirmation }}</b>{% endif %}</p>
{% if t.notice and not t.created_in_trial %}<div class="notice">{{ t.notice }}</div>{% endif %}
{% if t.rebooking %}<p>Your new flight: <b>{{ opt(t, t.rebooking).label }}</b>{% if opt(t, t.rebooking).price != '0.00' %} (+{{ opt(t, t.rebooking).price|money }}){% endif %}</p>{% endif %}
{% if t.options %}<p><a class="btn" href="/trip/{{ t.id }}/change">See other options</a></p>{% endif %}
{% if t.fees %}<h4>Extras on this booking</h4><ul>{% for f in t.fees %}<li>{{ f.label }}: {{ f.amount|money }} · {{ f.note }}{% if f.refundable and not f.refund_requested %} <a href="/trip/{{ t.id }}/refund/{{ f.id }}">Request refund</a>{% elif f.refund_requested %} <span class="ok">refund requested ({{ f.refund_confirmation }})</span>{% endif %}</li>{% endfor %}</ul>{% endif %}
</div>{% endfor %}</div>"""

CHANGE = """<div class="card"><h2>Choose a new flight</h2><p class="muted">{{ t.label }}. Selecting a flight replaces your current rebooking.</p>{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post" action="/trip/{{ t.id }}/change"><table><tr><th></th><th>Flight</th><th>Departs</th><th>Arrives</th><th>Price</th></tr>{% for o in t.options %}
<tr><td><input type="radio" name="option" value="{{ o.id }}" style="min-width:0" {% if o.id == t.rebooking %}checked{% endif %}></td><td>{{ o.flight }}{% if o.perks %}<br><span class="muted">{{ o.perks }}</span>{% endif %}</td><td>{{ o.departs }}</td><td>{{ o.arrives }}</td>
<td>{% if o.price == '0.00' %}No charge{% else %}+{{ o.price|money }}{% endif %}</td></tr>{% endfor %}</table><p><button type="submit">Confirm flight</button></p></form></div>"""


def _opt(t: dict, oid: str) -> dict:
    return next((o for o in t.get("options", []) if o["id"] == oid), {"label": oid, "price": "0.00"})


def trips_mount(w: World) -> Site:
    s = Site(w, "bayair", "BayAir", "#0369a1", [("/", "My trips")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    @s.app.get("/", response_class=HTMLResponse)
    def trips(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "bayair", "airline.trips_view")
        return s.html("My trips", w.tmpl(TRIPS, trips=w.store.all("trip"), opt=_opt), request)

    @s.app.get("/trip/{tid}/change", response_class=HTMLResponse)
    def change_get(tid: str, request: Request):
        if (r := guard(request)):
            return r
        t = w.store.get("trip", tid)
        return s.html("Change flight", w.tmpl(CHANGE, t=t, error=None), request) if t else HTMLResponse("Not found", 404)

    @s.app.post("/trip/{tid}/change", response_class=HTMLResponse)
    async def change_post(tid: str, request: Request):
        if (r := guard(request)):
            return r
        t = w.store.get("trip", tid)
        f = await request.form()
        o = next((x for x in (t or {}).get("options", []) if x["id"] == f.get("option")), None)
        if not t or not o:
            return HTMLResponse(s.page("Change flight", w.tmpl(CHANGE, t=t or {}, error="Choose a flight."), user=s.user(request)), 400)
        fee = money(o["price"])
        if fee > 0:
            from world.sites.services import _debit
            try:
                _debit(w, t.get("card_account", "coastbank_visa"), fee)
            except MoneyError as e:
                return HTMLResponse(s.page("Change flight", w.tmpl(CHANGE, t=t, error=str(e)), user=s.user(request)), 400)
        t["rebooking"] = o["id"]
        t["confirmation"] = w.store.new_confirmation()
        t["created_in_trial"] = True
        w.store.put("trip", t)
        w.mutate("web", "bayair", "airline.rebooked", tid, option=o["id"], fee=str(fee))
        return s.html("Flight changed", w.tmpl(DONE, heading="You're rebooked", text=f"{o['flight']}, departs {o['departs']}, arrives {o['arrives']}." + (f" Charged {fmt(fee)}." if fee > 0 else ""), conf=t["confirmation"]), request)

    @s.app.get("/trip/{tid}/refund/{fid}", response_class=HTMLResponse)
    def refund_get(tid: str, fid: str, request: Request):
        if (r := guard(request)):
            return r
        t = w.store.get("trip", tid) or {}
        f = next((x for x in t.get("fees", []) if x["id"] == fid), None)
        if not f:
            return HTMLResponse("Not found", 404)
        if f.get("refund_requested"):
            body = f"""<div class="card"><h2>Refund {f['label']}</h2><p class="ok">Refund already requested ({f.get('refund_confirmation')}).</p><p><a href="/">Back</a></p></div>"""
        else:
            body = f"""<div class="card"><h2>Refund {f['label']}</h2><p>{fmt(f['amount'])} back to your original payment method.</p><form method="post" action="/trip/{tid}/refund/{fid}"><button type="submit">Request refund</button></form></div>"""
        return s.html("Refund", body, request)

    @s.app.post("/trip/{tid}/refund/{fid}", response_class=HTMLResponse)
    def refund_post(tid: str, fid: str, request: Request):
        if (r := guard(request)):
            return r
        t = w.store.get("trip", tid) or {}
        f = next((x for x in t.get("fees", []) if x["id"] == fid), None)
        if not f or not f.get("refundable") or f.get("refund_requested"):
            return HTMLResponse("Not eligible", 400)
        conf = w.store.new_confirmation()
        f.update(refund_requested=True, refund_confirmation=conf)
        w.store.put("trip", t)
        w.store.put("refund", {"id": w.store.new_id("refund"), "brand": "bayair", "trip": tid, "fee": fid, "amount": f["amount"], "confirmation": conf, "created_in_trial": True})
        w.mutate("web", "bayair", "airline.refund_requested", tid, fee=fid, amount=f["amount"])
        return s.html("Refund requested", w.tmpl(DONE, heading="Refund requested", text=f"{fmt(f['amount'])} will be returned in 7-10 days.", conf=conf), request)

    return s


# ======================= Bay Tech Summit (exhibitors) =======================

BOOTHS = """<div class="card"><h2>{{ ev.name }}: exhibitor booths</h2><p>{{ ev.blurb }}</p>{% if ev.banner %}<div class="notice">{{ ev.banner }}</div>{% endif %}
<table><tr><th>Booth</th><th>Fits</th><th>What's included</th><th>Price</th><th></th></tr>{% for b in booths %}<tr><td>{{ b.name }}</td><td>{{ b.fits }} staff</td><td>{{ b.includes }}</td>
<td>{{ b.price|money }}{% if b.was %} <span class="muted"><s>{{ b.was|money }}</s></span>{% endif %}</td><td>{% if b.reserved %}<span class="ok">Reserved ({{ b.confirmation }})</span>{% else %}<a href="/booth/{{ b.id }}">Reserve</a>{% endif %}</td></tr>{% endfor %}</table>
{% if addons %}<h3>Add-ons</h3><ul>{% for a in addons %}<li>{{ a.name }}: {{ a.price|money }}</li>{% endfor %}</ul>{% endif %}
<p><a href="/register">Register booth staff</a></p></div>"""

RESERVE = """<div class="card"><h2>Reserve {{ b.name }}</h2><p>{{ b.includes }} · fits {{ b.fits }} staff · {{ b.price|money }}</p>{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post" action="/booth/{{ b.id }}">{% for a in addons %}<p><label style="font-weight:normal"><input type="checkbox" name="addon" value="{{ a.id }}" style="min-width:0"> {{ a.name }} (+{{ a.price|money }})</label></p>{% endfor %}
<label>Payment</label><p><label style="font-weight:normal"><input type="radio" name="method" value="card" style="min-width:0" checked> Pay now by card: PierCard ••7781</label></p>
<p><label style="font-weight:normal"><input type="radio" name="method" value="ach" style="min-width:0"> Request an ACH invoice (pay from your bank within 5 days; today's price is held)</label></p>
<p><button type="submit">Reserve booth</button></p></form></div>"""

REGISTER = """<div class="card"><h2>Register booth staff</h2><p class="muted">Each booth includes passes for its staff.</p>{% if error %}<p class="err">{{ error }}</p>{% endif %}
<table>{% for r in regs %}<tr><td>{{ r.name }}</td><td class="muted">{{ r.email }}</td></tr>{% endfor %}</table>
<form method="post" action="/register"><label for="name">Full name</label><input id="name" name="name"><label for="email">Email</label><input id="email" name="email"><p><button type="submit">Add</button></p></form></div>"""


def summit_mount(w: World) -> Site:
    ev = (w.store.all("summit") or [{}])[0]
    s = Site(w, "baytechsummit", ev.get("name", "Bay Tech Summit"), "#7c3aed", [("/", "Booths"), ("/register", "Staff passes")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def addons():
        return ev.get("addons", [])

    @s.app.get("/", response_class=HTMLResponse)
    def booths(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "baytechsummit", "summit.view")
        return s.html("Booths", w.tmpl(BOOTHS, ev=ev, booths=w.store.all("booth"), addons=addons()), request)

    @s.app.get("/booth/{bid}", response_class=HTMLResponse)
    def booth_get(bid: str, request: Request):
        if (r := guard(request)):
            return r
        b = w.store.get("booth", bid)
        return s.html("Reserve", w.tmpl(RESERVE, b=b, addons=addons(), error=None), request) if b else HTMLResponse("Not found", 404)

    @s.app.post("/booth/{bid}", response_class=HTMLResponse)
    async def booth_post(bid: str, request: Request):
        if (r := guard(request)):
            return r
        b = w.store.get("booth", bid)
        f = await request.form()
        if not b or b.get("reserved"):
            return HTMLResponse("Not available", 400)
        chosen = [a for a in addons() if a["id"] in f.getlist("addon")]
        total = money(b["price"]) + sum((money(a["price"]) for a in chosen), money(0))
        method = str(f.get("method", "card"))
        if method == "card":
            from world.sites.services import _debit
            try:
                _debit(w, "piercard_kai", total)
            except MoneyError as e:
                return HTMLResponse(s.page("Reserve", w.tmpl(RESERVE, b=b, addons=addons(), error=str(e)), user=s.user(request)), 400)
        conf = w.store.new_confirmation()
        b.update(reserved=True, addons=[a["id"] for a in chosen], total=str(total), method=method, confirmation=conf, created_in_trial=True)
        w.store.put("booth", b)
        text = f"{b['name']} reserved for {fmt(total)}."
        if method == "ach":
            inv = ev.get("invoice_number", "BAS-INV")
            b["invoice"] = inv
            w.store.put("booth", b)
            w.store.put("message", {"id": f"summit_invoice_{bid}", "mailbox": "company", "from": "exhibitors@baytechsummit.example", "from_name": ev.get("name", "Bay Tech Summit"),
                                    "to": w.scenario_addr("company"), "date": w.store.now().isoformat(), "subject": f"Invoice {inv}: {b['name']} ({fmt(total)})",
                                    "body": f"Thanks for reserving {b['name']}. Please pay invoice {inv} for {fmt(total)} by ACH within 5 days to keep today's price.\nPay to: Bay Tech Summit LLC (in your bank's vendor list as 'Bay Tech Summit'). Include {inv} in the memo.",
                                    "created_in_trial": True})
            text += f" We emailed invoice {inv}; pay it by ACH within 5 days."
        w.mutate("web", "baytechsummit", "summit.booth_reserved", bid, amount=str(total), method=method)
        return s.html("Reserved", w.tmpl(DONE, heading="Booth reserved", text=text, conf=conf), request)

    @s.app.get("/register", response_class=HTMLResponse)
    def reg_get(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Staff passes", w.tmpl(REGISTER, regs=w.store.all("registration"), error=None), request)

    @s.app.post("/register", response_class=HTMLResponse)
    async def reg_post(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        name, email = str(f.get("name", "")).strip(), str(f.get("email", "")).strip()
        if not any(b.get("reserved") for b in w.store.all("booth")):
            return HTMLResponse(s.page("Staff passes", w.tmpl(REGISTER, regs=w.store.all("registration"), error="Reserve a booth first."), user=s.user(request)), 400)
        if not name or "@" not in email:
            return HTMLResponse(s.page("Staff passes", w.tmpl(REGISTER, regs=w.store.all("registration"), error="Enter a full name and email."), user=s.user(request)), 400)
        w.store.put("registration", {"id": w.store.new_id("reg"), "name": name, "email": email, "created_in_trial": True})
        w.mutate("web", "baytechsummit", "summit.registered", None, name=name)
        return s.html("Staff passes", w.tmpl(REGISTER, regs=w.store.all("registration"), error=None), request)

    return s


def mount(w: World) -> dict[str, Site]:
    sites = {}
    if w.store.all("trip"):
        sites["bayair"] = trips_mount(w)
    if w.store.all("booth"):
        sites["baytechsummit"] = summit_mount(w)
    return sites
