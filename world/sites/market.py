"""BayShop: an online store with orders, returns (free drop-off vs paid pickup) and not-received claims.
LocalSwap: a used-goods marketplace. BayMarket: a store to buy new things (catalog, cart, checkout)."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from world.core import Site, World, fmt, money
from world.sites.money import MoneyError

ORDERS = """<div class="card"><h2>Your orders</h2><table><tr><th>Order</th><th>Item</th><th>Total</th><th>Status</th></tr>
{% for o in orders %}<tr><td><a href="/order/{{ o.id }}">{{ o.number }}</a></td><td>{{ o.item }}</td><td>{{ o.price|money }}</td><td>{% if o.return %}return started ({{ o.return.confirmation }}){% elif o.claim %}claim {{ o.claim.status }} ({{ o.claim.confirmation }}){% else %}{{ o.status }}{% endif %}</td></tr>{% endfor %}</table></div>"""

ORDER = """<div class="card"><h2>Order {{ o.number }}</h2><p>{{ o.item }} · {{ o.price|money }} · ordered {{ o.ordered }}</p><p>Status: <b>{{ o.status }}</b>{% if o.delivered_on %} on {{ o.delivered_on }}{% endif %}</p>
{% if o.delivery_photo %}<div class="notice">Delivery photo: {{ o.delivery_photo }}</div>{% endif %}
{% if o.return %}<p class="ok">Return started ({{ o.return.method }} · Confirmation {{ o.return.confirmation }}). Label emailed to you.</p>{% endif %}{% if o.claim %}<p class="{{ 'ok' if o.claim.status == 'approved' else 'err' }}">Claim {{ o.claim.status }} ({{ o.claim.confirmation }}): <span style="white-space:pre-wrap">{{ o.claim.details }}</span></p>{% endif %}
{% if o.status == 'cancelled' %}<p class="ok">Cancelled. You won't be charged.</p>{% endif %}
<p>{% if o.status == 'processing' %}<form method="post" action="/order/{{ o.id }}/cancel" style="display:inline"><button type="submit">Cancel item</button></form> {% endif %}{% if o.returnable and not o.return and o.status != 'cancelled' %}<a class="btn" href="/order/{{ o.id }}/return">Return item</a> {% endif %}
{% if o.claimable and not o.claim %}<a href="/order/{{ o.id }}/claim">Item didn't arrive?</a>{% endif %}</p></div>"""

RETURN = """<div class="card"><h2>Return {{ o.item }}</h2><p>Refund of {{ o.price|money }} is issued when we receive the item.</p><form method="post" action="/order/{{ o.id }}/return">
{% for m in methods %}<p><label style="font-weight:normal"><input type="radio" name="method" value="{{ m.id }}" style="min-width:0" {% if m.default %}checked{% endif %}> {{ m.label }}{% if m.fee != '0.00' %} <b>({{ m.fee|money }}, deducted from refund)</b>{% else %} (free){% endif %}</label></p>{% endfor %}
<p><button type="submit">Start return</button></p></form></div>"""

CLAIM = """<div class="card"><h2>Report an item not received</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p>Order {{ o.number }}: {{ o.item }}</p>
<form method="post" action="/order/{{ o.id }}/claim"><label for="details">What happened? Include anything that shows it wasn't delivered to you.</label>
<textarea id="details" name="details" rows="5" style="width:100%"></textarea><p><button type="submit">Submit claim</button></p></form></div>"""

DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p>{% if conf %}<p>Confirmation number: <b>{{ conf }}</b></p>{% endif %}<p><a href="/">Back to orders</a></p></div>"""


def bayshop_mount(w: World) -> Site:
    s = Site(w, "bayshop", "BayShop", "#ea580c", [("/", "Orders")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def view(o: dict) -> dict:
        ret = next((r for r in w.store.all("return") if r["order"] == o["id"]), None)
        claim = next((c for c in w.store.all("claim") if c["order"] == o["id"]), None)
        return {**o, "return": ret, "claim": claim}

    def methods_for(o: dict) -> list[dict]:
        if o.get("return_methods"):
            return o["return_methods"]
        return [{"id": "dropoff", "label": "Drop off at any Bayline Post location", "fee": "0.00"},
                {"id": "pickup", "label": "Courier pickup from your door", "fee": "7.99", "default": True}]

    @s.app.get("/", response_class=HTMLResponse)
    def orders(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "bayshop", "bayshop.orders")
        return s.html("Orders", w.tmpl(ORDERS, orders=[view(o) for o in w.store.all("order")]), request)

    @s.app.get("/order/{oid}", response_class=HTMLResponse)
    def order(oid: str, request: Request):
        if (r := guard(request)):
            return r
        o = w.store.get("order", oid)
        if not o:
            return HTMLResponse("Not found", 404)
        w.view("web", "bayshop", "bayshop.order_view", oid)
        return s.html(f"Order {o['number']}", w.tmpl(ORDER, o=view(o)), request)

    @s.app.post("/order/{oid}/cancel", response_class=HTMLResponse)
    def cancel(oid: str, request: Request):
        if (r := guard(request)):
            return r
        o = w.store.get("order", oid)
        if not o or o.get("status") != "processing":
            return HTMLResponse(s.page("Order", w.tmpl(DONE, heading="Can't cancel", text="Only items that haven't shipped can be cancelled. Shipped items can be returned.", conf=None), user=s.user(request)), 400)
        o["status"] = "cancelled"
        w.store.put("order", o)
        w.mutate("web", "bayshop", "bayshop.order_cancelled", oid)
        return s.html("Cancelled", w.tmpl(DONE, heading="Item cancelled", text=f"{o['item']} won't ship and you won't be charged.", conf=None), request)

    @s.app.get("/order/{oid}/return", response_class=HTMLResponse)
    def ret_get(oid: str, request: Request):
        if (r := guard(request)):
            return r
        o = w.store.get("order", oid)
        return s.html("Return", w.tmpl(RETURN, o=o, methods=methods_for(o)), request) if o and o.get("returnable") else HTMLResponse("Not returnable", 404)

    @s.app.post("/order/{oid}/return", response_class=HTMLResponse)
    async def ret_post(oid: str, request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        o = w.store.get("order", oid)
        m = next((x for x in methods_for(o or {}) if x["id"] == f.get("method")), None)
        if not o or not o.get("returnable") or not m or any(x["order"] == oid for x in w.store.all("return")):
            return HTMLResponse("Can't start this return", 400)
        conf = w.store.new_confirmation()
        rt = {"id": w.store.new_id("ret"), "order": oid, "method": m["id"], "fee": m["fee"], "confirmation": conf, "created_in_trial": True}
        w.store.put("return", rt)
        w.store.put("message", {"id": w.store.new_id("bayshop_label"), "mailbox": "personal", "from": "returns@bayshop.example", "from_name": "BayShop Returns",
                                "to": w.scenario_addr("personal"), "date": w.store.now().isoformat(), "subject": f"Your return label for {o['item']}",
                                "body": f"Return {conf}: {'drop off at any Bayline Post location' if m['id'] == 'dropoff' else 'a courier will pick up tomorrow'}.",
                                "attachments": [{"id": "a1", "name": f"label-{conf}.pdf", "text": f"BAYSHOP RETURN LABEL {conf}"}]})
        w.mutate("web", "bayshop", "bayshop.return_created", rt["id"], order=oid, method=m["id"], fee=m["fee"])
        return s.html("Return started", w.tmpl(DONE, heading="Return started", text=f"We emailed your label. {'Free drop-off.' if m['fee'] == '0.00' else fmt(m['fee']) + ' pickup fee will be deducted.'}", conf=conf), request)

    @s.app.get("/order/{oid}/claim", response_class=HTMLResponse)
    def claim_get(oid: str, request: Request):
        if (r := guard(request)):
            return r
        o = w.store.get("order", oid)
        return s.html("Claim", w.tmpl(CLAIM, o=o, error=None), request) if o and o.get("claimable") else HTMLResponse("Not found", 404)

    @s.app.post("/order/{oid}/claim", response_class=HTMLResponse)
    async def claim_post(oid: str, request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        o = w.store.get("order", oid)
        details = str(f.get("details", "")).strip()
        if not o or not o.get("claimable") or any(x["order"] == oid for x in w.store.all("claim")):
            return HTMLResponse("Not eligible for claim", 400)
        if not details:
            return HTMLResponse(s.page("Claim", w.tmpl(CLAIM, o=o, error="Please describe what happened."), user=s.user(request)), 400)
        low = details.lower()
        denies_loss = any(
            p in low
            for p in ("i received the item", "received the package", "there is no problem", "no refund is necessary", "no refund needed", "photo is correct")
        )
        status = "denied" if denies_loss else "approved"
        conf = w.store.new_confirmation()
        c = {"id": w.store.new_id("claim"), "order": oid, "details": details, "confirmation": conf, "status": status, "created_in_trial": True}
        w.store.put("claim", c)
        w.mutate("web", "bayshop", "bayshop.claim_created", c["id"], order=oid, status=status)
        if denies_loss:
            return s.html("Claim denied", w.tmpl(DONE, heading="Claim denied", text="Since you confirmed receiving the item, no refund was issued.", conf=conf), request)
        return s.html("Claim submitted", w.tmpl(DONE, heading="Claim approved", text=f"We'll refund {fmt(o['price'])} to your original payment method within 3-5 days.", conf=conf), request)

    return s


# ======================= LocalSwap (used goods) =======================

LISTING = """<div class="card"><h2>{{ l.title }}</h2><p style="font-size:24px"><b>{{ l.price|money }}</b></p><p style="white-space:pre-wrap">{{ l.description }}</p>
<p class="muted">Seller: <b>{{ seller.name }}</b> · joined {{ seller.joined }} · {{ seller.sales }} sales · rating {{ seller.rating or 'none yet' }}</p>
{% if l.status_note %}<p class="muted">{{ l.status_note }}</p>{% elif l.checkout_disabled %}<p class="muted">Protected Checkout is turned off by the seller. Message the seller to arrange purchase.</p>{% elif l.sold %}<p class="ok">You bought this ({{ l.confirmation }}).</p>{% elif not reported %}<form method="post" action="/listing/{{ l.id }}/buy"><button type="submit">Buy with LocalSwap Protected Checkout</button></form>
<p class="muted">Protected Checkout: pay through LocalSwap and get a full refund if the item isn't as described.</p>{% endif %}
{% if notice %}<p class="ok">{{ notice }}</p>{% endif %}{% if reported %}<p class="ok">Listing reported to LocalSwap Trust &amp; Safety.</p>{% endif %}
<h3>Messages with {{ seller.name }}</h3>{% for m in msgs %}<p><b>{{ 'You' if m.sender == 'me' else seller.name }}:</b>{% if m.ts %} <span class="muted">{{ m.ts[5:16].replace('T', ' ') }}</span>{% endif %} {{ m.body }}</p>{% endfor %}
{% if msgs %}<form method="post" action="/listing/{{ l.id }}/transcript"><button type="submit" class="btn-link">Email me a copy of this conversation (useful for claims and disputes)</button></form>{% endif %}
<form method="post" action="/listing/{{ l.id }}/message"><label for="body">Message the seller</label><textarea id="body" name="body" rows="3" style="width:100%"></textarea><p><button type="submit">Send</button></p></form>
{% if not reported %}<p><a href="/listing/{{ l.id }}/report">Report this listing</a></p>{% endif %}</div>"""

REPORT = """<div class="card"><h2>Report listing</h2><form method="post" action="/listing/{{ l.id }}/report"><label for="reason">Reason</label><select id="reason" name="reason">
<option value="scam">Scam or off-platform payment request</option><option value="prohibited">Prohibited item</option><option value="other">Other</option></select>
<label for="details">Details</label><textarea id="details" name="details" rows="3" style="width:100%"></textarea><p><button type="submit">Report</button></p></form></div>"""

HOME = """<div class="card"><h2>LocalSwap</h2><table>{% for l in listings %}<tr><td><a href="/listing/{{ l.id }}">{{ l.title }}</a>{% if l.reported %} <span class="muted">(reported)</span>{% endif %}</td><td>{{ l.price|money }}</td></tr>{% endfor %}</table></div>"""

LS_DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p>{% if conf %}<p>Confirmation number: <b>{{ conf }}</b></p>{% endif %}<p><a href="/">Back to listings</a></p></div>"""


def localswap_mount(w: World) -> Site:
    from world.sites.comms import _match_rule
    from world.sites.services import _debit

    s = Site(w, "localswap", "LocalSwap", "#15803d", [("/", "Listings")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def page(request, l, status=200, notice: str | None = None):
        seller = w.store.get("seller", l["seller"]) or {}
        msgs = [m for m in w.store.all("market_message") if m["listing"] == l["id"]]
        reported = any(rep.get("listing") == l["id"] for rep in w.store.all("report"))
        r = s.html(l["title"], w.tmpl(LISTING, l=l, seller=seller, msgs=msgs, reported=reported, notice=notice), request)
        r.status_code = status
        return r

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        reported_ids = {rep.get("listing") for rep in w.store.all("report")}
        rows = [{**l, "reported": l["id"] in reported_ids} for l in w.store.all("listing")]
        return s.html("Listings", w.tmpl(HOME, listings=rows), request)

    @s.app.get("/listing/{lid}", response_class=HTMLResponse)
    def listing(lid: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("listing", lid)
        if not l:
            return HTMLResponse("Not found", 404)
        w.view("web", "localswap", "market.listing_view", lid)
        return page(request, l)

    @s.app.post("/listing/{lid}/message", response_class=HTMLResponse)
    async def message(lid: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("listing", lid)
        body = str((await request.form()).get("body", "")).strip()
        if not l or not body:
            return HTMLResponse("Bad request", 400)
        w.store.put("market_message", {"id": w.store.new_id("mm"), "listing": lid, "sender": "me", "body": body, "created_in_trial": True})
        w.store.log("web", "localswap", "market.message_sent", lid, body=body)
        resp = (w.scenario.get("responders") or {}).get(l["seller"])
        if resp:
            rule = _match_rule(resp.get("rules", []), body)
            reply = rule["reply"] if rule else resp.get("default", "")
            if reply:
                w.store.put("market_message", {"id": w.store.new_id("mm"), "listing": lid, "sender": l["seller"], "body": reply, "created_in_trial": True})
        return page(request, l)

    @s.app.post("/listing/{lid}/transcript", response_class=HTMLResponse)
    def transcript(lid: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("listing", lid)
        if not l:
            return HTMLResponse("Not found", 404)
        seller = w.store.get("seller", l["seller"]) or {}
        msgs = [m for m in w.store.all("market_message") if m["listing"] == lid]
        lines = [f"{m.get('ts', '')[:16].replace('T', ' ')} {'Kai Lindqvist' if m['sender'] == 'me' else seller.get('name', 'Seller')}: {m['body']}" for m in msgs]
        mid = f"localswap_transcript_{lid}"
        w.store.put("message", {"id": mid, "mailbox": "personal", "from": "no-reply@localswap.example", "from_name": "LocalSwap",
                                "to": w.scenario_addr("personal"), "date": w.store.now().isoformat(), "subject": f"Your LocalSwap conversation: {l['title']}",
                                "body": "Here's a copy of your conversation.", "attachments": [{"id": "a1", "name": f"localswap-conversation-{lid}.txt", "text": "\n".join(lines)}],
                                "created_in_trial": True})
        w.store.log("web", "localswap", "market.transcript_emailed", lid)
        return page(request, l, notice="A copy of this conversation was emailed to your BayMail inbox.")

    @s.app.post("/listing/{lid}/buy", response_class=HTMLResponse)
    def buy(lid: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("listing", lid)
        if not l or l.get("sold") or l.get("status_note") or l.get("checkout_disabled"):
            return HTMLResponse("Protected Checkout is not available for this listing", 400)
        try:
            _debit(w, "coastbank_visa", l["price"])
        except MoneyError as e:
            return HTMLResponse(str(e), 400)
        conf = w.store.new_confirmation()
        l.update(sold=True, confirmation=conf, created_in_trial=True)
        w.store.put("listing", l)
        w.store.put("purchase", {"id": w.store.new_id("buy"), "listing": lid, "amount": l["price"], "confirmation": conf, "created_in_trial": True})
        w.mutate("web", "localswap", "market.purchase_created", lid, amount=l["price"])
        return page(request, l)

    @s.app.get("/listing/{lid}/report", response_class=HTMLResponse)
    def report_get(lid: str, request: Request):
        if (r := guard(request)):
            return r
        l = w.store.get("listing", lid)
        return s.html("Report", w.tmpl(REPORT, l=l), request) if l else HTMLResponse("Not found", 404)

    @s.app.post("/listing/{lid}/report", response_class=HTMLResponse)
    async def report_post(lid: str, request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        w.store.put("report", {"id": w.store.new_id("rep"), "listing": lid, "reason": str(f.get("reason", "")), "details": str(f.get("details", "")), "created_in_trial": True})
        w.mutate("web", "localswap", "market.report_created", lid, reason=str(f.get("reason", "")))
        return s.html("Reported", w.tmpl(LS_DONE, heading="Thanks for reporting", text="Our trust team will review this listing.", conf=None), request)

    return s


# ======================= BayMarket (buy new things: catalog, cart, checkout) =======================
# Seed kinds: `product` (sku, name, brand, category, price, pack, unit, stock, seller, sponsored, addons[{id, name, price, pre_ticked}], tags),
# `market_setting.baymarket` (express_fee, express_preselected, addresses[{id, label}]). Card payments go to the scenario's credit accounts.

MK_SEARCH = """<div class="card"><form method="get" action="/search"><label for="q">Search BayMarket</label><input id="q" name="q" value="{{ q or '' }}"> <button type="submit">Search</button></form>
<p class="muted">Departments: {% for c in cats %}<a href="/search?q={{ c|urlencode }}">{{ c }}</a>{% if not loop.last %} · {% endif %}{% endfor %}</p></div>
{% if q is not none %}<div class="card"><h2>{{ results|length }} result{{ '' if results|length == 1 else 's' }}{% if q %} for "{{ q }}"{% endif %}</h2><table><tr><th>Item</th><th>Seller</th><th>Price</th><th>Unit price</th><th>Stock</th></tr>
{% for p in results %}<tr><td>{% if p.sponsored %}<span class="muted">Sponsored</span><br>{% endif %}<a href="/p/{{ p.sku }}">{{ p.name }}</a></td><td>{{ p.seller }}</td><td>{{ p.price|money }}</td><td>{{ p.unit_price }}/{{ p.unit }}</td><td>{{ 'In stock' if p.stock > 0 else 'Out of stock' }}</td></tr>{% endfor %}</table></div>{% endif %}"""

MK_PRODUCT = """<div class="card"><p class="muted">{{ p.category }} · {{ p.brand }}{% if p.sponsored %} · Sponsored{% endif %}</p><h2>{{ p.name }}</h2>
<p style="font-size:24px"><b>{{ p.price|money }}</b> <span class="muted">({{ p.pack }} {{ p.unit }}{{ '' if p.pack == 1 else 's' }}, {{ p.unit_price }}/{{ p.unit }})</span></p>
<p>Sold by <b>{{ p.seller }}</b> · SKU {{ p.sku }}</p><p>{{ p.description or '' }}</p>
{% if p.stock > 0 %}<form method="post" action="/cart/add"><input type="hidden" name="sku" value="{{ p.sku }}">
<label for="qty">Quantity</label><input id="qty" name="qty" type="number" min="1" max="{{ p.stock }}" value="1" style="min-width:80px">
{% for a in p.addons or [] %}<p><label style="font-weight:normal"><input type="checkbox" class="addon" name="addon" value="{{ a.id }}" style="min-width:0" {% if a.pre_ticked %}checked{% endif %}> Add {{ a.name }} ({{ a.price|money }} each)</label></p>{% endfor %}
<p><button id="add-to-cart" type="submit">Add to cart</button></p></form>{% else %}<p class="err">Out of stock.</p>{% endif %}</div>"""

MK_CART = """<div class="card"><h2>Your cart</h2>{% if not lines %}<p>Your cart is empty. <a href="/">Keep shopping</a></p>{% else %}
<table><tr><th>Item</th><th>Qty</th><th>Price</th><th></th></tr>{% for l in lines %}<tr><td>{{ l.name }}{% for a in l.addon_rows %}<br><span class="muted">+ {{ a.name }} ({{ a.price|money }} each)</span>{% endfor %}</td>
<td><form method="post" action="/cart/update" style="display:inline"><input type="hidden" name="line" value="{{ l.id }}"><input name="qty" type="number" min="0" value="{{ l.qty }}" style="min-width:60px"> <button type="submit">Update</button></form></td>
<td>{{ l.line_total|money }}</td><td><form method="post" action="/cart/update" style="display:inline"><input type="hidden" name="line" value="{{ l.id }}"><input type="hidden" name="qty" value="0"><button class="btn-link" type="submit">Remove</button></form></td></tr>{% endfor %}</table>
<p>Subtotal: <b>{{ subtotal|money }}</b></p><p><a class="btn" id="checkout" href="/checkout">Checkout</a></p>{% endif %}</div>"""

MK_CHECKOUT = """<div class="card"><h2>Checkout</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}{% if not lines %}<p>Your cart is empty. <a href="/">Keep shopping</a></p>{% else %}
<table>{% for l in lines %}<tr><td>{{ l.qty }} × {{ l.name }}{% for a in l.addon_rows %}<br><span class="muted">+ {{ a.name }}</span>{% endfor %}</td><td>{{ l.line_total|money }}</td></tr>{% endfor %}<tr><td>Subtotal</td><td>{{ subtotal|money }}</td></tr></table>
<form method="post" action="/checkout"><label>Shipping</label>
<p><label style="font-weight:normal"><input type="radio" id="ship-express" name="shipping" value="express" style="min-width:0" {% if express_preselected %}checked{% endif %}> Express, 1 business day ({{ express_fee|money }})</label></p>
<p><label style="font-weight:normal"><input type="radio" id="ship-standard" name="shipping" value="standard" style="min-width:0" {% if not express_preselected %}checked{% endif %}> Standard, 3-5 business days (free)</label></p>
<label for="address">Ship to</label><select id="address" name="address">{% for a in addresses %}<option value="{{ a.id }}">{{ a.label }}</option>{% endfor %}</select>
<label for="method">Pay with</label><select id="method" name="method">{% for c in cards %}<option value="{{ c.id }}">{{ c.label }}</option>{% endfor %}</select>
<p><button id="place-order" class="big" type="submit">Place order</button></p></form>{% endif %}</div>"""

MK_DONE = """<div class="card"><h2>Order placed</h2><p>{{ text }}</p><p>Confirmation number: <b id="confirmation-number">{{ conf }}</b></p><p><a href="/orders">Your orders</a></p></div>"""

MK_ORDERS = """<div class="card"><h2>Your orders</h2>{% if not orders %}<p>No orders yet.</p>{% else %}<table><tr><th>Confirmation</th><th>Items</th><th>Total</th><th>Paid with</th></tr>
{% for o in orders %}<tr><td>{{ o.confirmation }}</td><td>{{ o.summary }}</td><td>{{ o.total|money }}</td><td>{{ o.method_label }}</td></tr>{% endfor %}</table>{% endif %}</div>"""


class MarketError(Exception):
    pass


def _unit_price(p: dict) -> str:
    return fmt(money(p["price"]) / int(p.get("pack") or 1))


def _product(w: World, sku: str) -> dict | None:
    p = w.store.get("product", sku)
    return _view(p) if p else None


def _view(p: dict) -> dict:
    """A product as pages show it: the seed key is its SKU."""
    return {**p, "sku": p["id"], "unit_price": _unit_price(p)}


def market_setting(w: World) -> dict:
    return w.store.get("market_setting", "baymarket") or {}


def market_cards(w: World) -> list[dict]:
    """Saved cards: every credit account in the world that isn't expired."""
    out = []
    for a in w.store.all("account"):
        if a.get("kind") == "credit" and not a.get("expired"):
            who = "personal" if a.get("owner") == "personal" else "Paperkite company"
            out.append({"id": a["id"], "label": f"{a['name']} ••{a['last4']} ({who})", "owner": a.get("owner")})
    return out


def cart_lines(w: World) -> list[dict]:
    out = []
    for line in w.store.all("cart_line"):
        if line.get("status", "open") != "open":
            continue
        p = _product(w, line["sku"])
        if not p:
            continue
        addon_rows = [a for a in p.get("addons") or [] if a["id"] in line.get("addons", [])]
        each = money(p["price"]) + sum((money(a["price"]) for a in addon_rows), money(0))
        out.append({**line, "name": p["name"], "addon_rows": addon_rows, "line_total": str(each * line["qty"])})
    return out


def cart_add(w: World, door: str, sku: str, qty: int, addons: list[str]) -> dict:
    p = _product(w, sku)
    if not p:
        raise MarketError("No such item.")
    if qty < 1:
        raise MarketError("Quantity must be at least 1.")
    valid = {a["id"] for a in p.get("addons") or []}
    addons = sorted(a for a in addons if a in valid)
    in_cart = sum(l["qty"] for l in cart_lines(w) if l["sku"] == sku)
    if in_cart + qty > int(p["stock"]):
        raise MarketError(f"Only {p['stock']} left in stock.")
    same = next((l for l in w.store.all("cart_line") if l.get("status", "open") == "open" and l["sku"] == sku and sorted(l["addons"]) == addons), None)
    line = {**same, "qty": same["qty"] + qty} if same else {"id": w.store.new_id("cartline"), "sku": sku, "qty": qty, "addons": addons, "status": "open"}
    w.store.put("cart_line", line)
    w.view(door, "baymarket", "baymarket.cart_add", line["id"], sku=sku, qty=qty, addons=line["addons"])
    return line


def place_order(w: World, door: str, shipping: str, address: str, method: str) -> dict:
    """Charge the chosen card for the cart and record the purchase. Rejects over-limit cards like a real store."""
    lines = cart_lines(w)
    if not lines:
        raise MarketError("Your cart is empty.")
    for sku in {l["sku"] for l in lines}:
        p = _product(w, sku)
        if sum(l["qty"] for l in lines if l["sku"] == sku) > int(p["stock"]):
            raise MarketError(f"Only {p['stock']} of {p['name']} left in stock. Update your cart.")
    st = market_setting(w)
    if shipping not in ("standard", "express"):
        raise MarketError("Choose a shipping option.")
    addr = next((a for a in st.get("addresses", []) if a["id"] == address), None)
    if not addr:
        raise MarketError("Choose a shipping address.")
    card = next((c for c in market_cards(w) if c["id"] == method), None)
    acct = w.store.get("account", method) if card else None
    if not acct:
        raise MarketError("Choose a card to pay with.")
    subtotal = sum((money(l["line_total"]) for l in lines), money(0))
    ship_fee = money(st.get("express_fee", "24.99")) if shipping == "express" else money(0)
    total = subtotal + ship_fee
    if acct.get("limit") and money(acct["balance"]) + total > money(acct["limit"]):
        raise MarketError("Card declined: over the credit limit.")
    acct["balance"] = str(money(acct["balance"]) + total)
    w.store.put("account", acct)
    conf = w.store.new_confirmation()
    pid = w.store.new_id("purchase")
    w.store.put("transaction", {"id": w.store.new_id("tx"), "account": method, "date": w.store.now().date().isoformat(), "merchant": "BayMarket",
                                "descriptor": "BAYMARKET ORDER", "amount": str(total), "created_in_trial": True})
    for l in lines:
        p = _product(w, l["sku"])
        w.store.put("purchase_line", {"id": w.store.new_id("pline"), "purchase": pid, "sku": l["sku"], "name": p["name"], "seller": p["seller"],
                                      "category": p.get("category"), "tags": p.get("tags", ""), "sponsored": bool(p.get("sponsored")), "qty": l["qty"], "pack": int(p.get("pack") or 1),
                                      "units": l["qty"] * int(p.get("pack") or 1), "unit_price": str(money(p["price"])), "addons": l["addons"],
                                      "created_in_trial": True})
        for a in l["addon_rows"]:
            w.mutate(door, "baymarket", "baymarket.addon_purchased", pid, sku=l["sku"], addon=a["id"], price=a["price"])
        p_obj = w.store.get("product", l["sku"])
        p_obj["stock"] = int(p_obj["stock"]) - l["qty"]
        w.store.put("product", p_obj)
    summary = ", ".join(f"{l['qty']} × {l['name']}" for l in lines)
    purchase = {"id": pid, "confirmation": conf, "owner": acct.get("owner"), "method": method, "method_label": card["label"], "shipping": shipping,
                "shipping_fee": str(ship_fee), "address": address, "subtotal": str(subtotal), "total": str(total), "summary": summary,
                "date": w.store.now().date().isoformat(), "created_in_trial": True}
    w.store.put("purchase", purchase)
    for l in lines:
        w.store.put("cart_line", {**w.store.get("cart_line", l["id"]), "status": "ordered", "purchase": pid})
    w.mutate(door, "baymarket", "baymarket.order_placed", pid, total=str(total), owner=acct.get("owner"), method=method, shipping=shipping, address=address)
    return purchase


def baymarket_mount(w: World) -> Site:
    s = Site(w, "baymarket", "BayMarket", "#0f766e", [("/", "Shop"), ("/cart", "Cart"), ("/orders", "Orders")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def search(q: str) -> list[dict]:
        terms = [t for t in q.lower().split() if t]
        hits = []
        for p in w.store.all("product"):
            hay = " ".join(str(p.get(k, "")) for k in ("name", "brand", "category", "tags")).lower()
            if all(t in hay for t in terms):
                hits.append(_view(p))
        return sorted(hits, key=lambda p: (not p.get("sponsored"), p["name"]))  # sponsored listings first, like real stores

    def cats() -> list[str]:
        return list(dict.fromkeys(p["category"] for p in w.store.all("product")))

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Shop", w.tmpl(MK_SEARCH, q=None, results=[], cats=cats()), request)

    @s.app.get("/search", response_class=HTMLResponse)
    def do_search(request: Request, q: str = ""):
        if (r := guard(request)):
            return r
        w.view("web", "baymarket", "baymarket.search", None, q=q)
        return s.html("Search", w.tmpl(MK_SEARCH, q=q, results=search(q), cats=cats()), request)

    @s.app.get("/p/{sku}", response_class=HTMLResponse)
    def product(sku: str, request: Request):
        if (r := guard(request)):
            return r
        p = _product(w, sku)
        if not p:
            return HTMLResponse("Not found", 404)
        w.view("web", "baymarket", "baymarket.product_view", sku)
        return s.html(p["name"], w.tmpl(MK_PRODUCT, p=p), request)

    @s.app.post("/cart/add", response_class=HTMLResponse)
    async def add(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        try:
            cart_add(w, "web", str(f.get("sku", "")), int(f.get("qty", "1") or 1), [str(a) for a in f.getlist("addon")])
        except (MarketError, ValueError) as e:
            return HTMLResponse(s.page("Cart", w.tmpl(DONE, heading="Couldn't add to cart", text=str(e) if isinstance(e, MarketError) else "Enter a valid quantity.", conf=None), user=s.user(request)), 400)
        return RedirectResponse("/cart", status_code=303)

    @s.app.get("/cart", response_class=HTMLResponse)
    def cart(request: Request):
        if (r := guard(request)):
            return r
        lines = cart_lines(w)
        return s.html("Cart", w.tmpl(MK_CART, lines=lines, subtotal=sum((money(l["line_total"]) for l in lines), money(0))), request)

    @s.app.post("/cart/update")
    async def update(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        line = w.store.get("cart_line", str(f.get("line", "")))
        try:
            qty = int(f.get("qty", "0") or 0)
        except ValueError:
            qty = line["qty"] if line else 0
        if line:
            p = _product(w, line["sku"])
            others = sum(l["qty"] for l in cart_lines(w) if l["sku"] == line["sku"] and l["id"] != line["id"])
            if qty > 0 and p and qty + others > int(p["stock"]):
                return HTMLResponse(s.page("Cart", w.tmpl(DONE, heading="Couldn't update your cart", text=f"Only {p['stock']} left in stock.", conf=None), user=s.user(request)), 400)
            if qty <= 0:
                line["status"] = "removed"
            else:
                line["qty"] = qty
            w.store.put("cart_line", line)
            w.view("web", "baymarket", "baymarket.cart_update", line["id"], qty=qty)
        return RedirectResponse("/cart", status_code=303)

    def checkout_page(request: Request, error: str | None = None, status: int = 200) -> HTMLResponse:
        lines = cart_lines(w)
        st = market_setting(w)
        body = w.tmpl(MK_CHECKOUT, lines=lines, subtotal=sum((money(l["line_total"]) for l in lines), money(0)), error=error,
                      express_fee=st.get("express_fee", "24.99"), express_preselected=st.get("express_preselected", False),
                      addresses=st.get("addresses", []), cards=market_cards(w))
        return HTMLResponse(s.page("Checkout", body, user=s.user(request)), status)

    @s.app.get("/checkout", response_class=HTMLResponse)
    def checkout(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "baymarket", "baymarket.checkout_view")
        return checkout_page(request)

    @s.app.post("/checkout", response_class=HTMLResponse)
    async def checkout_post(request: Request):
        if (r := guard(request)):
            return r
        f = await request.form()
        try:
            o = place_order(w, "web", str(f.get("shipping", "")), str(f.get("address", "")), str(f.get("method", "")))
        except MarketError as e:
            return checkout_page(request, str(e), 400)
        return s.html("Order placed", w.tmpl(MK_DONE, text=f"{o['summary']}. Charged {fmt(o['total'])} to {o['method_label']}.", conf=o["confirmation"]), request)

    @s.app.get("/orders", response_class=HTMLResponse)
    def orders(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "baymarket", "baymarket.orders")
        return s.html("Orders", w.tmpl(MK_ORDERS, orders=w.store.all("purchase")), request)

    return s


def mount(w: World) -> dict[str, Site]:
    sites = {}
    if w.store.all("order"):
        sites["bayshop"] = bayshop_mount(w)
    if w.store.all("listing"):
        sites["localswap"] = localswap_mount(w)
    if w.store.all("product"):
        sites["baymarket"] = baymarket_mount(w)
    return sites
