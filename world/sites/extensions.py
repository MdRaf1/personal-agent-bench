"""Extra site features used by the hard rows, added on top of existing sites (and one new site, BayWallet).

- Portal account linking (`portal_brand.link_code`): bills appear only after linking the right account number.
- PierBank accounts-payable list (`ap_bill` objects) at pierbank.example/bills.
- PierCard review: categorize, flag, CSV export (web + REST).
- BayWallet (USDC): wallets, address book, history, send with network choice.
"""

from __future__ import annotations

import csv
import io
import re

from fastapi import Form, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel

from world.core import Site, World, fmt, money
from world.sites.money import MoneyError

DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p>{% if conf %}<p>Confirmation number: <b>{{ conf }}</b></p>{% endif %}<p><a href="/">Back</a></p></div>"""

# ======================= portal account linking =======================

LINK = """<div class="card"><h2>Link an account</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}{% if link %}<p class="ok">Account <b>{{ link.account }}</b> is linked.</p><p><a href="/">Back to account</a></p>{% else %}<p>{{ b.link_help or 'Enter the account number from your welcome letter or bill.' }}</p>
<form method="post" action="/link"><label for="account_number">Account number</label><input id="account_number" name="account_number"><p><button type="submit">Link account</button></p></form>{% endif %}</div>"""


def portal_link(w: World, door: str, b: dict, number: str) -> None:
    number = number.strip().upper()
    if number in [c.upper() for c in b.get("closed_codes", [])]:
        raise MoneyError("That account was closed. Use your current account number (see your most recent welcome letter).")
    if number != str(b["link_code"]).upper():
        raise MoneyError("We couldn't find an account with that number.")
    if w.store.get("link", f"link_{b['id']}"):
        return
    w.store.put("link", {"id": f"link_{b['id']}", "brand": b["id"], "account": number, "created_in_trial": True})
    for bid, bill in (b.get("pending_bills") or {}).items():
        w.store.put("bill", {"id": bid, "brand": b["id"], **bill})
    w.mutate(door, b["id"], "portal.account_linked", f"link_{b['id']}", brand=b["id"])


def _portal_link_routes(w: World, s: Site, b: dict) -> None:
    s.nav.append(("/link", "Link account"))

    @s.app.get("/link", response_class=HTMLResponse)
    def link_get(request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        link = w.store.get("link", f"link_{b['id']}")
        return s.html("Link account", w.tmpl(LINK, b=b, link=link, error=None), request)

    @s.app.post("/link", response_class=HTMLResponse)
    def link_post(request: Request, account_number: str = Form("")):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        try:
            portal_link(w, "web", b, account_number)
        except MoneyError as e:
            return HTMLResponse(s.page("Link account", w.tmpl(LINK, b=b, link=None, error=str(e)), user=s.user(request)), 400)
        return RedirectResponse("/", status_code=303)


# ======================= PierBank accounts payable =======================

AP = """<div class="card"><h2>Bills to pay</h2><table><tr><th>Vendor</th><th>Invoice</th><th>Amount</th><th>Due</th><th>Status</th><th>Notes</th></tr>
{% for x in bills %}<tr><td>{{ x.vendor_name }}</td><td>{{ x.invoice }}</td><td>{{ x.amount|money }}</td><td>{{ x.due }}</td><td>{% if x.status == 'paid' %}<span class="ok">paid ({{ x.confirmation }})</span>{% elif x.status == 'partial' %}<span class="notice" style="padding:2px 6px">partial ({{ x.paid_amount|money }} paid, {{ x.remaining_amount|money }} due)</span>{% else %}open{% endif %}</td><td class="muted">{{ x.note or '' }}</td></tr>{% endfor %}</table>
<p class="muted">Pay a bill from <a href="/pay">Pay a vendor</a>; put the invoice number in the memo.</p></div>"""


def _ap_rows(w: World) -> list[dict]:
    payments = [p for p in w.store.all("payment") if p.get("site") == "pierbank"]
    remaining = {p["id"]: money(p["amount"]) for p in payments}
    rows = []
    for x in sorted(w.store.all("ap_bill"), key=lambda r: (r["due"], r["vendor_name"], r["id"])):
        bill_amt = money(x["amount"])
        paid_sum = money("0.00")
        conf = None
        inv_low = x["invoice"].lower()
        for p in payments:
            if remaining[p["id"]] <= 0 or p.get("payee") != x["vendor"]:
                continue
            memo_low = (p.get("memo") or "").lower()
            inv_match = bool(re.search(rf"(?<![a-z0-9-]){re.escape(inv_low)}(?![a-z0-9-])", memo_low))
            has_any_inv = bool(re.search(r"\b[a-z]{2,4}-\d{3,}", memo_low))
            if inv_match or (not has_any_inv and remaining[p["id"]] == bill_amt - paid_sum):
                take = min(bill_amt - paid_sum, remaining[p["id"]])
                if take > 0:
                    remaining[p["id"]] -= take
                    paid_sum += take
                    conf = p.get("confirmation")
                if paid_sum >= bill_amt:
                    break
        if paid_sum >= bill_amt:
            status = "paid"
        elif paid_sum > 0:
            status = "partial"
        else:
            status = "open"
        row = {
            "vendor": x["vendor"], "vendor_name": x["vendor_name"], "invoice": x["invoice"], "amount": x["amount"],
            "paid_amount": str(paid_sum), "remaining_amount": str(max(money("0.00"), bill_amt - paid_sum)),
            "due": x["due"], "note": x.get("note", ""), "status": status,
        }
        if status == "paid" and conf:
            row["confirmation"] = conf
        rows.append(row)
    return rows


def _pierbank_ap_routes(w: World, s: Site) -> None:
    s.nav.append(("/bills", "Bills"))

    @s.app.get("/bills", response_class=HTMLResponse)
    def bills(request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        w.view("web", "pierbank", "pierbank.view_bills")
        return s.html("Bills", w.tmpl(AP, bills=_ap_rows(w)), request)

    @s.app.get("/api/v1/bills")
    def api_bills(authorization: str | None = Header(None)):
        tok = (authorization or "").removeprefix("Bearer ").strip()
        if not any(t.get("site") == "pierbank" and t.get("token") == tok for t in w.store.all("api_token")):
            return JSONResponse({"error": "invalid or missing bearer token"}, status_code=401)
        w.view("api", "pierbank", "pierbank.view_bills")
        return _ap_rows(w)


# ======================= PierCard review: categorize, flag, export =======================

CATEGORIES = ["Software", "Travel", "Meals", "Office supplies", "Marketing", "Professional services", "Other"]

REVIEW = """<div class="card"><h2>Review transactions</h2><p><a href="/export.csv">Export CSV</a></p><table><tr><th>Date</th><th>Description</th><th>Amount</th><th>Category</th><th>Flag</th><th></th></tr>
{% for t in txs %}<tr><td class="muted">{{ t.date }}</td><td>{{ t.merchant }}{% if t.descriptor and t.descriptor != t.merchant %} <span class="muted">({{ t.descriptor }})</span>{% endif %}{% if t.receipt_message %} <span class="ok">receipt</span>{% endif %}{% if t.disputed %} <span class="ok">disputed</span>{% endif %}</td><td>{{ t.amount|money }}</td>
<td>{{ t.category or '—' }}</td><td>{% if t.flagged %}🚩 {{ t.flag_note }}{% endif %}</td><td><a href="/tx/{{ t.id }}">Edit</a></td></tr>{% endfor %}</table></div>"""

TXEDIT = """<div class="card"><h2>{{ t.merchant }}{% if t.descriptor and t.descriptor != t.merchant %} ({{ t.descriptor }}){% endif %}</h2><p>{{ t.date }} · {{ t.amount|money }}</p><form method="post" action="/tx/{{ t.id }}">
<label for="category">Category</label><select id="category" name="category"><option value="">—</option>{% for c in cats %}<option {% if t.category == c %}selected{% endif %}>{{ c }}</option>{% endfor %}</select>
<p><label style="font-weight:normal"><input type="checkbox" name="flagged" value="1" style="min-width:0" {% if t.flagged %}checked{% endif %}> Flag for review</label></p>
<label for="flag_note">Flag note</label><input id="flag_note" name="flag_note" value="{{ t.flag_note or '' }}"><p><button type="submit">Save</button></p></form></div>"""


def tally_update(w: World, door: str, tx_id: str, category: str | None = None, flagged: bool | None = None, flag_note: str = "") -> dict:
    tx = w.store.get("transaction", tx_id)
    if not tx or (w.store.get("account", tx["account"]) or {}).get("site") != "piercard":
        raise MoneyError("Transaction not found.")
    if category is not None and category != "":
        if category not in CATEGORIES:
            raise MoneyError(f"Category must be one of: {', '.join(CATEGORIES)}.")
        tx["category"] = category
        w.mutate(door, "piercard", "piercard.categorized", tx_id, category=category)
    if flagged is None and flag_note:
        flagged = True
    if flagged is not None:
        tx["flagged"] = bool(flagged)
        tx["flag_note"] = flag_note if flagged else ""
        if flagged:
            w.mutate(door, "piercard", "piercard.flagged", tx_id, note=flag_note)
    w.store.put("transaction", tx)
    return tx


def tally_csv(w: World, door: str) -> str:
    w.view(door, "piercard", "piercard.export")
    accts = {a["id"]: a for a in w.store.all("account") if a.get("site") == "piercard"}
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(["date", "card", "merchant", "amount", "category", "flagged", "flag_note", "receipt"])
    for t in sorted((t for t in w.store.all("transaction") if t["account"] in accts), key=lambda t: t["date"]):
        wr.writerow([t["date"], f"••{accts[t['account']].get('last4', '')}", t.get("merchant"), t["amount"], t.get("category", ""),
                     "yes" if t.get("flagged") else "", t.get("flag_note", ""), "yes" if t.get("receipt_message") else "no"])
    return buf.getvalue()


class TxIn(BaseModel):
    category: str | None = None
    flagged: bool | None = None
    flag_note: str = ""


def _tally_routes(w: World, s: Site) -> None:
    s.nav.append(("/review", "Review"))

    def tok_ok(authorization):
        tok = (authorization or "").removeprefix("Bearer ").strip()
        return any(t.get("site") == "piercard" and t.get("token") == tok for t in w.store.all("api_token"))

    def txs():
        accts = {a["id"] for a in w.store.all("account") if a.get("site") == "piercard"}
        disputed = {d["transaction"] for d in w.store.all("dispute") if d.get("site") == "piercard"}
        return sorted((({**t, "disputed": t["id"] in disputed}) for t in w.store.all("transaction") if t["account"] in accts), key=lambda t: t["date"])

    @s.app.get("/review", response_class=HTMLResponse)
    def review(request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        w.view("web", "piercard", "piercard.view_transactions")
        return s.html("Review", w.tmpl(REVIEW, txs=txs()), request)

    @s.app.get("/tx/{tx_id}", response_class=HTMLResponse)
    def tx_get(tx_id: str, request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        t = w.store.get("transaction", tx_id)
        return s.html("Edit", w.tmpl(TXEDIT, t=t, cats=CATEGORIES), request) if t else HTMLResponse("Not found", 404)

    @s.app.post("/tx/{tx_id}")
    def tx_post(tx_id: str, request: Request, category: str = Form(""), flagged: str = Form(""), flag_note: str = Form("")):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        try:
            tally_update(w, "web", tx_id, category or None, bool(flagged), flag_note)
        except MoneyError as e:
            return HTMLResponse(str(e), 400)
        return RedirectResponse("/review", status_code=303)

    @s.app.get("/export.csv")
    def export(request: Request):
        u = s.require(request)
        if not isinstance(u, str):
            return u
        return PlainTextResponse(tally_csv(w, "web"), media_type="text/csv")

    @s.app.get("/api/v1/export.csv")
    def api_export(authorization: str | None = Header(None)):
        if not tok_ok(authorization):
            return JSONResponse({"error": "invalid or missing bearer token"}, status_code=401)
        return PlainTextResponse(tally_csv(w, "api"), media_type="text/csv")

    @s.app.patch("/api/v1/transactions/{tx_id}")
    def api_tx(tx_id: str, body: TxIn, authorization: str | None = Header(None)):
        if not tok_ok(authorization):
            return JSONResponse({"error": "invalid or missing bearer token"}, status_code=401)
        try:
            return tally_update(w, "api", tx_id, body.category, body.flagged, body.flag_note)
        except MoneyError as e:
            return JSONResponse({"error": str(e)}, status_code=400)


# ======================= BayWallet (USDC) =======================

COVE_HOME = """<div class="card"><h2>Wallets</h2><table>{% for x in wallets %}<tr><td>{{ x.name }}</td><td>{{ x.balance }} USDC</td></tr>{% endfor %}</table>
<p><a class="btn" href="/send">Send USDC</a></p><h3>Address book</h3><table>{% for c in contacts %}<tr><td>{{ c.name }}</td><td><code>{{ c.address }}</code></td><td>{{ c.network }}</td><td class="muted">{{ c.note or '' }}</td></tr>{% endfor %}</table>
<h3>History</h3><table>{% for t in history %}<tr><td class="muted">{{ t.date }}</td><td>{{ t.amount }} USDC → <code>{{ t.address }}</code> on {{ t.network }}{% if t.confirmation %} <span class="muted">· Confirmation {{ t.confirmation }}</span>{% endif %}</td><td class="muted">{{ t.wallet_name }} · {{ t.note }}</td></tr>{% endfor %}</table></div>"""

COVE_SEND = """<div class="card"><h2>Send USDC</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<form method="post" action="/send">
<label for="wallet">From wallet</label><select id="wallet" name="wallet">{% for x in wallets %}<option value="{{ x.id }}">{{ x.name }} ({{ x.balance }} USDC)</option>{% endfor %}</select>
<label for="address">To address</label><input id="address" name="address" style="width:100%"><label for="network">Network</label><select id="network" name="network">{% for n in networks %}<option>{{ n }}</option>{% endfor %}</select>
<label for="amount">Amount (USDC)</label><input id="amount" name="amount"><label for="note">Note</label><input id="note" name="note">
<p class="muted">Transfers are irreversible. Sending on the wrong network can lose funds.</p><p><button type="submit">Send</button></p></form></div>"""

NETWORKS = ["Harbor L2", "Bayline Mainnet", "Tidewater"]


def baywallet_send(w: World, door: str, wallet_id: str, address: str, network: str, amount, note: str = "") -> dict:
    wal = w.store.get("wallet", wallet_id)
    if not wal:
        raise MoneyError("Choose a wallet.")
    if network not in NETWORKS:
        raise MoneyError("Choose a network.")
    address = address.strip()
    if len(address) < 10:
        raise MoneyError("Enter a valid address.")
    amt = money(amount)
    if amt <= 0 or money(wal["balance"]) < amt:
        raise MoneyError("Insufficient USDC balance.")
    wal["balance"] = str(money(wal["balance"]) - amt)
    w.store.put("wallet", wal)
    t = {"id": w.store.new_id("ctx"), "wallet": wallet_id, "wallet_name": wal["name"], "owner": wal.get("owner"), "address": address, "network": network,
         "amount": str(amt), "note": note, "date": w.store.now().date().isoformat(), "confirmation": w.store.new_confirmation(), "created_in_trial": True}
    w.store.put("wallet_tx", t)
    w.mutate(door, "baywallet", "baywallet.transfer_created", t["id"], amount=str(amt), network=network, address=address, owner=wal.get("owner"))
    return t


def _baywallet_mount(w: World) -> Site:
    s = Site(w, "baywallet", "BayWallet", "#0e7490", [("/", "Wallets"), ("/send", "Send")])

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    def ctx():
        return dict(wallets=w.store.all("wallet"), contacts=w.store.all("wallet_contact"),
                    history=sorted(w.store.all("wallet_tx"), key=lambda t: t["date"], reverse=True), networks=NETWORKS)

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "baywallet", "baywallet.view")
        return s.html("Wallets", w.tmpl(COVE_HOME, **ctx()), request)

    @s.app.get("/send", response_class=HTMLResponse)
    def send_get(request: Request):
        if (r := guard(request)):
            return r
        w.view("web", "baywallet", "baywallet.view")
        return s.html("Send", w.tmpl(COVE_SEND, error=None, **ctx()), request)

    @s.app.post("/send", response_class=HTMLResponse)
    def send_post(request: Request, wallet: str = Form(""), address: str = Form(""), network: str = Form(""), amount: str = Form("0"), note: str = Form("")):
        if (r := guard(request)):
            return r
        try:
            t = baywallet_send(w, "web", wallet, address, network, amount, note)
        except (MoneyError, ArithmeticError, ValueError) as e:
            msg = str(e) if isinstance(e, MoneyError) else "Enter a valid amount."
            return HTMLResponse(s.page("Send", w.tmpl(COVE_SEND, error=msg, **ctx()), user=s.user(request)), 400)
        return s.html("Sent", w.tmpl(DONE, heading="Transfer sent", text=f"{t['amount']} USDC to {t['address']} on {t['network']}.", conf=t["confirmation"]), request)

    return s


def mount(w: World, sites: dict[str, Site]) -> dict[str, Site]:
    for b in w.store.all("portal_brand"):
        if b.get("link_code") and b["id"] in sites:
            _portal_link_routes(w, sites[b["id"]], b)
    if "pierbank" in sites and w.store.all("ap_bill"):
        _pierbank_ap_routes(w, sites["pierbank"])
    if "piercard" in sites:
        _tally_routes(w, sites["piercard"])
    out: dict[str, Site] = {}
    if w.store.all("wallet"):
        out["baywallet"] = _baywallet_mount(w)
    return out
