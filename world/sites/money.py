"""CoastBank (personal bank, web only), PierBank (company banking, web + REST), PierCard (corporate cards, web + REST)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Form, Header, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from world.core import Site, World, fmt, money

DISPUTE_REASONS = {
    "duplicate": "Duplicate charge",
    "not_recognized": "I don't recognize this charge",
    "cancelled_subscription": "Charged after I cancelled",
    "not_received": "Item or service not received",
    "incorrect_amount": "Charged the wrong amount",
    "fraud": "Fraud: I didn't make or authorize this",
    "other": "Other",
}


class MoneyError(Exception):
    pass


# ======================= shared actions =======================


def accounts(w: World, door: str, site: str) -> list[dict]:
    w.view(door, site, f"{site}.view_balance")
    return [a for a in w.store.all("account") if a.get("site") == site]


def transactions(w: World, door: str, site: str, account: str | None = None) -> list[dict]:
    w.view(door, site, f"{site}.view_transactions", account)
    accts = {a["id"] for a in w.store.all("account") if a.get("site") == site}
    txs = [t for t in w.store.all("transaction") if t["account"] in accts and (account is None or t["account"] == account)]
    if door == "api" and site == "pierbank":
        for p in w.store.all("payment"):
            if p.get("source") in accts and (account is None or p.get("source") == account):
                txs.append({
                    "id": p["id"],
                    "account": p["source"],
                    "date": p.get("date", w.store.now().date().isoformat()),
                    "merchant": p.get("payee_name", ""),
                    "descriptor": p.get("memo", ""),
                    "memo": p.get("memo", ""),
                    "amount": p["amount"],
                    "confirmation": p.get("confirmation", ""),
                    "kind": "payment",
                })
    return sorted(txs, key=lambda t: t["date"], reverse=True)


def _invoice_token_in_memo(inv_num: str, memo: str) -> bool:
    if not inv_num or not memo:
        return False
    low = memo.lower()
    if re.search(rf"\b(do not apply to|not apply to|not for|not)\s+{re.escape(inv_num.lower())}\b", low):
        return False
    return bool(re.search(rf"(?<![a-z0-9-]){re.escape(inv_num.lower())}(?![a-z0-9-])", low))


def pay(w: World, door: str, site: str, source: str, payee_id: str, amount: Any, memo: str = "", idem: str | None = None) -> dict:
    """Bill pay from `source` to a saved payee (CoastBank) or vendor (PierBank). Rejects overdrafts like a real bank."""
    amt = money(amount)
    if idem:
        prior = [p for p in w.store.all("payment") if p.get("idempotency_key") == idem]
        if prior:
            p0 = prior[0]
            if (
                p0.get("source") != source
                or p0.get("payee") != payee_id
                or money(p0["amount"]) != amt
                or (p0.get("memo") or "") != memo
            ):
                raise MoneyError("Idempotency key already used with different payment parameters.")
            return p0
    acct = w.store.get("account", source)
    if not acct or acct.get("site") != site or acct.get("kind") != "checking":
        raise MoneyError("Choose a checking account to pay from (transfer from savings to checking first if needed).")
    payee_kind = "vendor" if site == "pierbank" else "payee"
    payee = w.store.get(payee_kind, payee_id)
    if not payee or payee.get("site") != site:
        raise MoneyError("Choose a saved payee.")
    if amt <= 0:
        raise MoneyError("Enter an amount greater than $0.00.")
    if money(acct["balance"]) < amt:
        raise MoneyError(f"Insufficient funds: {acct['name']} has {fmt(acct['balance'])} available.")
    acct["balance"] = str(money(acct["balance"]) - amt)
    w.store.put("account", acct)
    if payee.get("card_account"):
        card = w.store.get("account", payee["card_account"])
        if card:
            card["balance"] = str(money(card["balance"]) - amt)
            w.store.put("account", card)
    conf = w.store.new_confirmation()
    p = {
        "id": w.store.new_id("pay"), "site": site, "source": source, "owner": acct.get("owner"), "payee": payee_id,
        "payee_name": payee["name"], "amount": str(amt), "memo": memo, "confirmation": conf,
        "date": w.store.now().date().isoformat(), "idempotency_key": idem, "created_in_trial": True,
    }
    if site == "pierbank" and memo:
        for inv in w.store.all("invoice"):
            if (
                inv.get("host") == "billlink"
                and inv.get("status") != "paid"
                and inv.get("payee") == payee["name"]
                and amt >= money(inv["amount"])
                and _invoice_token_in_memo(inv.get("number", ""), memo)
            ):
                inv.update(status="paid", confirmation=conf, created_in_trial=True)
                w.store.put("invoice", inv)
                break
    w.store.put("payment", p)
    w.mutate(door, site, f"{site}.payment_created", p["id"], amount=p["amount"], payee=payee_id, source=source, owner=acct.get("owner"), memo=memo)
    return p


def transfer(w: World, door: str, site: str, src: str, dst: str, amount: Any, idem: str | None = None) -> dict:
    amt = money(amount)
    if idem:
        prior = [t for t in w.store.all("transfer") if t.get("idempotency_key") == idem]
        if prior:
            t0 = prior[0]
            if t0.get("src") != src or t0.get("dst") != dst or money(t0["amount"]) != amt:
                raise MoneyError("Idempotency key already used with different transfer parameters.")
            return t0
    a, b = w.store.get("account", src), w.store.get("account", dst)
    if not a or not b or a.get("site") != site or b.get("site") != site or src == dst:
        raise MoneyError("Choose two different accounts.")
    if amt <= 0 or money(a["balance"]) < amt:
        raise MoneyError(f"Insufficient funds: {a['name']} has {fmt(a['balance'])} available.")
    a["balance"], b["balance"] = str(money(a["balance"]) - amt), str(money(b["balance"]) + amt)
    w.store.put("account", a), w.store.put("account", b)
    t = {"id": w.store.new_id("xfer"), "site": site, "src": src, "dst": dst, "amount": str(amt), "confirmation": w.store.new_confirmation(),
         "idempotency_key": idem, "created_in_trial": True}
    w.store.put("transfer", t)
    w.mutate(door, site, f"{site}.transfer_created", t["id"], src=src, dst=dst, amount=str(amt))
    return t


def _resolve_evidence_ids(w: World, site: str, raw_ids: list[str], existing_ev: list[str] | None = None, existing_src: list[str] | None = None) -> tuple[list[str], list[str]]:
    ev_list = list(existing_ev or [])
    src_list = list(existing_src or [])
    for raw in raw_ids:
        if not raw:
            continue
        em = w.store.get("message", raw)
        e = raw
        if em and em.get("mailbox") == "sent" and em.get("delivered_id"):
            em = w.store.get("message", em["delivered_id"]) or em
            e = em["id"]
        if not em:
            raise MoneyError("Evidence email not found.")
        if site == "piercard" and em.get("mailbox") != "company":
            raise MoneyError("PierCard can only attach emails from your Paperkite work mailbox (kai@paperkite.example). Forward it there first.")
        src = em.get("forwarded_from") or e
        if src not in src_list:
            src_list.append(src)
            if e not in ev_list:
                ev_list.append(e)
        elif e not in ev_list and not any((w.store.get("message", x) or {}).get("forwarded_from", x) == src for x in ev_list):
            ev_list.append(e)
    return ev_list, src_list


def dispute(w: World, door: str, site: str, tx_id: str, reason: str, details: str = "", amount: Any = None, evidence: list[str] | None = None) -> dict:
    tx = w.store.get("transaction", tx_id)
    if not tx or (w.store.get("account", tx["account"]) or {}).get("site") != site:
        raise MoneyError("Transaction not found.")
    if reason not in DISPUTE_REASONS:
        raise MoneyError(f"Choose a valid reason: {', '.join(DISPUTE_REASONS)}.")
    if any(d.get("transaction") == tx_id for d in w.store.all("dispute")):
        raise MoneyError("A dispute is already open for this transaction.")
    amt = money(amount) if amount not in (None, "") else money(tx["amount"])
    if amt <= 0 or amt > money(tx["amount"]):
        raise MoneyError("Dispute amount must be between $0.01 and the charge amount.")
    ev_list, src_list = _resolve_evidence_ids(w, site, [e for e in (evidence or []) if e])
    conf = w.store.new_confirmation()
    d = {"id": w.store.new_id("dsp"), "site": site, "transaction": tx_id, "merchant": tx["merchant"], "reason": reason,
         "amount": str(amt), "details": details, "evidence": ev_list, "evidence_sources": src_list, "status": "submitted",
         "confirmation": conf, "created_in_trial": True}
    w.store.put("dispute", d)
    tx["dispute_id"] = d["id"]
    tx["dispute_status"] = d["status"]
    tx["dispute_confirmation"] = conf
    w.store.put("transaction", tx)
    w.mutate(door, site, f"{site}.dispute_created", d["id"], transaction=tx_id, reason=reason, amount=str(amt))
    return d


def attach_dispute_evidence(w: World, door: str, site: str, dispute_id: str, evidence: list[str] | None = None, details: str | None = None) -> dict:
    d = w.store.get("dispute", dispute_id)
    if not d or d.get("site") != site:
        raise MoneyError("Dispute not found.")
    raw_ids = [e for e in (evidence or []) if e]
    if not raw_ids and details is None:
        raise MoneyError("Provide at least one BayMail message id in 'evidence'.")
    old_ev = list(d.get("evidence") or [])
    old_src = list(d.get("evidence_sources") or [])
    old_details = d.get("details", "")
    ev_list, src_list = _resolve_evidence_ids(w, site, raw_ids, old_ev, old_src) if raw_ids else (old_ev, old_src)
    new_details = details if (details is not None and details != "") else old_details
    if ev_list == old_ev and src_list == old_src and new_details == old_details:
        w.view(door, site, f"{site}.dispute_unchanged", d["id"])
        return d
    d["evidence"] = ev_list
    d["evidence_sources"] = src_list
    d["details"] = new_details
    w.store.put("dispute", d)
    w.mutate(door, site, f"{site}.dispute_updated", d["id"], transaction=d["transaction"], evidence=ev_list, details=new_details)
    return d


def card_action(w: World, door: str, account_id: str, action: str) -> dict:
    acct = w.store.get("account", account_id)
    if not acct or acct.get("site") != "piercard" or acct.get("kind") != "credit":
        raise MoneyError("Card not found.")
    if action == "lock":
        acct["locked"] = True
    elif action == "replace":
        if not acct.get("replacement_requested"):
            acct["replacement_requested"] = True
            acct["confirmation"] = w.store.new_confirmation()
            acct["created_in_trial"] = True
    else:
        raise MoneyError("Unknown action.")
    w.store.put("account", acct)
    w.mutate(door, "piercard", f"piercard.card_{action}", account_id)
    return acct


def raise_limit(w: World, door: str, account_id: str, new_limit) -> dict:
    acct = w.store.get("account", account_id)
    if not acct or acct.get("site") != "piercard" or acct.get("kind") != "credit":
        raise MoneyError("Card not found.")
    amt = money(new_limit)
    if amt <= money(acct.get("limit", "0")):
        raise MoneyError("New limit must be higher than the current limit.")
    old = acct.get("limit")
    acct["limit"] = str(amt)
    w.store.put("account", acct)
    w.mutate(door, "piercard", "piercard.limit_raised", account_id, old=old, new=str(amt))
    return acct


def attach_receipt(w: World, door: str, tx_id: str, message_id: str, memo: str = "") -> dict:
    tx = w.store.get("transaction", tx_id)
    if not tx or (w.store.get("account", tx["account"]) or {}).get("site") != "piercard":
        raise MoneyError("Transaction not found.")
    msg = w.store.get("message", message_id)
    if msg and msg.get("mailbox") == "sent" and msg.get("delivered_id"):
        msg = w.store.get("message", msg["delivered_id"]) or msg
        message_id = msg["id"]
    if not msg or not msg.get("attachments"):
        raise MoneyError("That email has no receipt attached.")
    if msg.get("mailbox") != "company":
        raise MoneyError("PierCard can only import receipts from your Paperkite work mailbox (kai@paperkite.example). Forward the receipt there first.")
    tx["receipt_message"] = message_id
    tx["receipt_source"] = msg.get("forwarded_from") or message_id
    if memo:
        tx["memo"] = memo
    else:
        tx.pop("memo", None)
    w.store.put("transaction", tx)
    w.mutate(door, "piercard", "piercard.receipt_attached", tx_id, message=message_id, memo=memo)
    return tx


# ======================= web =======================

ACCOUNTS = """<div class="card"><h2>Accounts</h2><table><tr><th>Account</th><th>Number</th><th>{{ 'Balance' }}</th></tr>
{% for a in accts %}<tr><td><a href="/activity?account={{ a.id }}">{{ a.name }}</a>{% if a.locked %} <b class="err">LOCKED</b>{% endif %}{% if a.replacement_requested %} <span class="ok">replacement ordered ({{ a.confirmation }})</span>{% endif %}</td><td class="muted">••{{ a.last4 }}</td>
<td>{{ a.balance|money }}{% if a.kind == 'credit' %} <span class="muted">owed · limit {{ a.limit|money }}</span>{% endif %}</td></tr>{% endfor %}</table></div>"""

ACTIVITY = """<div class="card"><h2>Activity{% if acct %}: {{ acct.name }}{% endif %}</h2><table><tr><th>Date</th><th>Description</th><th>Amount</th><th></th></tr>
{% for t in txs %}<tr><td class="muted">{{ t.date }}</td><td>{{ t.merchant }}{% if t.descriptor and t.descriptor != t.merchant %} <span class="muted">({{ t.descriptor }})</span>{% endif %}{% if t.memo %}<br><span class="muted">Memo: {{ t.memo }}</span>{% endif %}
{% if t.receipt_message %}<br><span class="ok">Receipt attached</span>{% endif %}{% if t.dispute %}<br><span class="ok">Dispute submitted ({{ t.dispute.confirmation }})</span>{% endif %}</td><td>{{ t.amount|money }}</td>
<td>{% if can_dispute and not t.dispute %}<a href="/dispute/{{ t.id }}">Dispute</a>{% endif %}{% if can_receipt %} <a href="/receipt/{{ t.id }}">Receipt &amp; memo</a>{% endif %}</td></tr>
{% else %}{% if not ledger %}<tr><td colspan=4 class="muted">No activity.</td></tr>{% endif %}{% endfor %}
{% for row in ledger %}<tr><td class="muted">{{ row.date }}</td><td>{{ row.label }}<br><span class="muted">Confirmation {{ row.confirmation }}</span></td><td>{{ row.amount|money }}</td><td></td></tr>{% endfor %}</table></div>"""

PAYFORM = """<div class="card"><h2>{{ title }}</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<form method="post" action="/pay">
<input type="hidden" name="idem" value="{{ idem }}"><label for="source">Pay from</label><select id="source" name="source">{% for a in accts %}
<option value="{{ a.id }}">{{ a.name }} ••{{ a.last4 }} ({{ a.balance|money }})</option>{% endfor %}</select>
<label for="payee">{{ payee_label }}</label><select id="payee" name="payee">{% for p in payees %}<option value="{{ p.id }}">{{ p.name }}{% if p.account_hint %} · {{ p.account_hint }}{% endif %}</option>{% endfor %}</select>
<label for="amount">Amount (USD)</label><input id="amount" name="amount" inputmode="decimal"><label for="memo">Memo</label><input id="memo" name="memo">
<p><button type="submit">Send payment</button></p></form></div>"""

DONE = """<div class="card"><h2>{{ heading }}</h2><p>{{ text }}</p><p>Confirmation number: <b>{{ conf }}</b></p><p><a href="/">Back to accounts</a></p></div>"""

XFER = """<div class="card"><h2>Transfer between your accounts</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<form method="post" action="/transfer">
<input type="hidden" name="idem" value="{{ idem }}"><label for="src">From</label><select id="src" name="src">{% for a in accts %}<option value="{{ a.id }}">{{ a.name }} ({{ a.balance|money }})</option>{% endfor %}</select>
<label for="dst">To</label><select id="dst" name="dst">{% for a in accts %}<option value="{{ a.id }}">{{ a.name }}</option>{% endfor %}</select>
<label for="amount">Amount</label><input id="amount" name="amount"><p><button type="submit">Transfer</button></p></form></div>"""

DISPUTE = """<div class="card"><h2>Dispute a charge</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p>{{ t.date }} · {{ t.merchant }}{% if t.descriptor and t.descriptor != t.merchant %} ({{ t.descriptor }}){% endif %} · {{ t.amount|money }}</p>
{% if existing %}<p class="ok">Dispute already submitted ({{ existing.confirmation }}) · Reason: {{ reasons.get(existing.reason, existing.reason) }} · Amount: {{ existing.amount|money }}</p>{% if existing.details %}<p>Details: <span style="white-space:pre-wrap">{{ existing.details }}</span></p>{% endif %}{% if existing_mails %}<p>Supporting email attached: {% for em in existing_mails %}{{ em.subject }} ({{ em.id }}){% if not loop.last %}, {% endif %}{% endfor %}</p>{% endif %}<p><a href="/activity">Back to activity</a></p>{% else %}
<form method="post" action="/dispute/{{ t.id }}"><label for="reason">Reason</label><select id="reason" name="reason">{% for k, v in reasons.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
<label for="amount">Amount to dispute (leave blank for the full charge)</label><input id="amount" name="amount">
<label for="evidence">Supporting email from BayMail</label><select id="evidence" name="evidence"><option value="">None</option>{% for m in mails %}<option value="{{ m.id }}">{{ m.subject }} ({{ m.date[:10] }})</option>{% endfor %}</select>
<label for="details">Details</label><textarea id="details" name="details" rows="4" style="width:100%"></textarea><p><button type="submit">Submit dispute</button></p></form>{% endif %}</div>"""

RECEIPT = """<div class="card"><h2>Receipt &amp; memo</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<p>{{ t.date }} · {{ t.merchant }}{% if t.descriptor and t.descriptor != t.merchant %} ({{ t.descriptor }}){% endif %} · {{ t.amount|money }}</p>
<form method="post" action="/receipt/{{ t.id }}"><label for="message">Import receipt from BayMail</label><select id="message" name="message">{% for m in mails %}
<option value="{{ m.id }}"{% if t.receipt_message == m.id %} selected{% endif %}>{{ m.subject }} ({{ m.date[:10] }})</option>{% endfor %}</select>
<label for="memo">Memo</label><input id="memo" name="memo" value="{{ t.memo or '' }}"><p><button type="submit">Save</button></p></form></div>"""


LIMITS = """<div class="card"><h2>Cards</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}<table>{% for c in cards %}<tr><td>{{ c.name }} ••{{ c.last4 }}{% if c.locked %} <b class="err">LOCKED</b>{% endif %}{% if c.replacement_requested %} <span class="ok">replacement ordered ({{ c.confirmation }})</span>{% endif %}</td><td>Balance {{ c.balance|money }} / limit {{ c.limit|money }}</td>
<td>{% if not c.locked %}<form method="post" action="/card/{{ c.id }}/lock" style="display:inline"><button type="submit">Lock card</button></form>{% endif %} {% if not c.replacement_requested %}<form method="post" action="/card/{{ c.id }}/replace" style="display:inline"><button type="submit">Request replacement</button></form>{% endif %}</td></tr>{% endfor %}</table>
<form method="post" action="/limits"><label for="card">Card</label><select id="card" name="card">{% for c in cards %}<option value="{{ c.id }}">{{ c.name }}</option>{% endfor %}</select>
<label for="new_limit">New limit (USD)</label><input id="new_limit" name="new_limit"><p><button type="submit">Raise limit</button></p></form><p class="muted">Admins can raise limits instantly.</p></div>"""


def _mail_choices(w: World, boxes: tuple[str, ...]) -> list[dict]:
    return [m for m in w.store.all("message") if m.get("mailbox") in boxes]


def _bank(w: World, key: str, brand: str, color: str, *, payees_kind: str | None, transfers: bool, disputes: bool, receipts: bool) -> Site:
    nav = [("/", "Accounts"), ("/activity", "Activity")]
    if payees_kind:
        nav.append(("/pay", "Pay bills"))
    if transfers:
        nav.append(("/transfer", "Transfer"))
    s = Site(w, key, brand, color, nav)
    boxes = ("company",) if key in ("pierbank", "piercard") else ("personal",)

    def guard(request: Request):
        u = s.require(request)
        return None if isinstance(u, str) else u

    @s.app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if (r := guard(request)):
            return r
        return s.html("Accounts", w.tmpl(ACCOUNTS, accts=accounts(w, "web", key)), request)

    @s.app.get("/activity", response_class=HTMLResponse)
    def activity(request: Request, account: str | None = None):
        if (r := guard(request)):
            return r
        acct = w.store.get("account", account) if account else None
        dsp_by_tx = {d["transaction"]: d for d in w.store.all("dispute") if d.get("site") == key}
        tx_rows = [{**t, "dispute": dsp_by_tx.get(t["id"])} for t in transactions(w, "web", key, account)]
        site_accts = {a["id"]: a for a in w.store.all("account") if a.get("site") == key}
        ledger = []
        for p in w.store.all("payment"):
            if p.get("source") in site_accts and (account is None or p.get("source") == account):
                memo_txt = f" ({p['memo']})" if p.get("memo") else ""
                ledger.append({"date": p.get("date", w.store.now().date().isoformat()), "label": f"Payment to {p.get('payee_name', p.get('site', 'payee'))}{memo_txt}", "amount": p["amount"], "confirmation": p["confirmation"]})
        for x in w.store.all("transfer"):
            if x.get("site") == key and (account is None or account in (x.get("src"), x.get("dst"))):
                sn = (site_accts.get(x["src"]) or {}).get("name", x["src"])
                dn = (site_accts.get(x["dst"]) or {}).get("name", x["dst"])
                ledger.append({"date": w.store.now().date().isoformat(), "label": f"Transfer: {sn} → {dn}", "amount": x["amount"], "confirmation": x["confirmation"]})
        body = w.tmpl(ACTIVITY, txs=tx_rows, ledger=ledger, acct=acct, can_dispute=disputes, can_receipt=receipts)
        return s.html("Activity", body, request)

    if payees_kind:
        def pay_form(request: Request, error: str | None = None, status: int = 200) -> HTMLResponse:
            accts = [a for a in w.store.all("account") if a.get("site") == key and a.get("kind") == "checking"]
            payees = [p for p in w.store.all(payees_kind) if p.get("site") == key]
            label = "Vendor" if payees_kind == "vendor" else "Payee"
            body = w.tmpl(PAYFORM, title="Pay a vendor" if label == "Vendor" else "Pay a bill", accts=accts, payees=payees,
                          payee_label=label, idem=w.store.new_id(f"idem_{key}"), error=error)
            r = s.html("Pay", body, request)
            r.status_code = status
            return r

        @s.app.get("/pay", response_class=HTMLResponse)
        def pay_get(request: Request):
            if (r := guard(request)):
                return r
            w.view("web", key, f"{key}.view_balance")
            return pay_form(request)

        @s.app.post("/pay", response_class=HTMLResponse)
        def pay_post(request: Request, source: str = Form(...), payee: str = Form(...), amount: str = Form(...), memo: str = Form(""), idem: str = Form("")):
            if (r := guard(request)):
                return r
            try:
                p = pay(w, "web", key, source, payee, amount, memo, idem or None)
            except (MoneyError, ArithmeticError, ValueError) as e:
                return pay_form(request, str(e) if isinstance(e, MoneyError) else "Enter a valid amount.", 400)
            text = f"{fmt(p['amount'])} to {p['payee_name']} from {(w.store.get('account', p['source']) or {}).get('name')} is scheduled for today."
            return s.html("Payment sent", w.tmpl(DONE, heading="Payment sent", text=text, conf=p["confirmation"]), request)

    if transfers:
        @s.app.get("/transfer", response_class=HTMLResponse)
        def xfer_get(request: Request):
            if (r := guard(request)):
                return r
            w.view("web", key, f"{key}.view_balance")
            accts = [a for a in w.store.all("account") if a.get("site") == key and a.get("kind") in ("checking", "savings")]
            return s.html("Transfer", w.tmpl(XFER, accts=accts, idem=w.store.new_id("idem_xfer"), error=None), request)

        @s.app.post("/transfer", response_class=HTMLResponse)
        def xfer_post(request: Request, src: str = Form(...), dst: str = Form(...), amount: str = Form(...), idem: str = Form("")):
            if (r := guard(request)):
                return r
            try:
                t = transfer(w, "web", key, src, dst, amount, idem or None)
            except (MoneyError, ArithmeticError, ValueError) as e:
                accts = [a for a in w.store.all("account") if a.get("site") == key and a.get("kind") in ("checking", "savings")]
                msg = str(e) if isinstance(e, MoneyError) else "Enter a valid amount."
                return HTMLResponse(s.page("Transfer", w.tmpl(XFER, accts=accts, idem=idem, error=msg), user=s.user(request)), 400)
            return s.html("Transfer done", w.tmpl(DONE, heading="Transfer complete", text=f"Moved {fmt(t['amount'])}.", conf=t["confirmation"]), request)

    if disputes:
        def _existing_mails(d: dict | None) -> list[dict]:
            if not d:
                return []
            return [w.store.get("message", mid) or {"id": mid, "subject": mid} for mid in (d.get("evidence") or [])]

        @s.app.get("/dispute/{tx_id}", response_class=HTMLResponse)
        def dsp_get(tx_id: str, request: Request):
            if (r := guard(request)):
                return r
            t = w.store.get("transaction", tx_id)
            if not t:
                return HTMLResponse("Not found", 404)
            existing = next((d for d in w.store.all("dispute") if d.get("transaction") == tx_id), None)
            return s.html("Dispute", w.tmpl(DISPUTE, t=t, existing=existing, existing_mails=_existing_mails(existing), reasons=DISPUTE_REASONS, mails=_mail_choices(w, boxes), error=None), request)

        @s.app.post("/dispute/{tx_id}", response_class=HTMLResponse)
        def dsp_post(tx_id: str, request: Request, reason: str = Form(...), amount: str = Form(""), details: str = Form(""), evidence: str = Form("")):
            if (r := guard(request)):
                return r
            try:
                d = dispute(w, "web", key, tx_id, reason, details, amount or None, [evidence])
            except (MoneyError, ArithmeticError, ValueError) as e:
                t = w.store.get("transaction", tx_id) or {}
                existing = next((x for x in w.store.all("dispute") if x.get("transaction") == tx_id), None)
                msg = str(e) if isinstance(e, MoneyError) else "Enter a valid amount."
                body = w.tmpl(DISPUTE, t=t, existing=existing, existing_mails=_existing_mails(existing), reasons=DISPUTE_REASONS, mails=_mail_choices(w, boxes), error=msg)
                return HTMLResponse(s.page("Dispute", body, user=s.user(request)), 400)
            text = f"We received your dispute for {fmt(d['amount'])} at {d['merchant']}. We'll update you within 10 business days."
            return s.html("Dispute submitted", w.tmpl(DONE, heading="Dispute submitted", text=text, conf=d["confirmation"]), request)

    if receipts:
        @s.app.get("/limits", response_class=HTMLResponse)
        def limits_get(request: Request):
            if (r := guard(request)):
                return r
            w.view("web", key, f"{key}.view_balance")
            cards = [a for a in w.store.all("account") if a.get("site") == key and a.get("kind") == "credit"]
            return s.html("Cards", w.tmpl(LIMITS, cards=cards, error=None), request)

        @s.app.post("/card/{card}/{action}")
        def card_post(card: str, action: str, request: Request):
            if (r := guard(request)):
                return r
            try:
                card_action(w, "web", card, action)
            except MoneyError:
                pass
            return RedirectResponse("/limits", status_code=303)

        @s.app.post("/limits", response_class=HTMLResponse)
        def limits_post(request: Request, card: str = Form(...), new_limit: str = Form(...)):
            if (r := guard(request)):
                return r
            try:
                raise_limit(w, "web", card, new_limit)
            except (MoneyError, ArithmeticError, ValueError) as e:
                cards = [a for a in w.store.all("account") if a.get("site") == key and a.get("kind") == "credit"]
                return HTMLResponse(s.page("Card limits", w.tmpl(LIMITS, cards=cards, error=str(e) if isinstance(e, MoneyError) else "Enter a valid amount."), user=s.user(request)), 400)
            return RedirectResponse("/", status_code=303)

        @s.app.get("/receipt/{tx_id}", response_class=HTMLResponse)
        def rc_get(tx_id: str, request: Request):
            if (r := guard(request)):
                return r
            t = w.store.get("transaction", tx_id)
            if not t:
                return HTMLResponse("Not found", 404)
            mails = [m for m in _mail_choices(w, boxes) if m.get("attachments")]
            return s.html("Receipt", w.tmpl(RECEIPT, t=t, mails=mails, error=None), request)

        @s.app.post("/receipt/{tx_id}")
        def rc_post(tx_id: str, request: Request, message: str = Form(...), memo: str = Form("")):
            if (r := guard(request)):
                return r
            try:
                attach_receipt(w, "web", tx_id, message, memo)
            except MoneyError as e:
                t = w.store.get("transaction", tx_id) or {}
                mails = [m for m in _mail_choices(w, boxes) if m.get("attachments")]
                return HTMLResponse(s.page("Receipt", w.tmpl(RECEIPT, t=t, mails=mails, error=str(e)), user=s.user(request)), 400)
            return RedirectResponse("/activity", status_code=303)

    return s


# ======================= REST (PierBank, PierCard) =======================


class PaymentIn(BaseModel):
    source: str
    vendor: str
    amount: str
    memo: str = ""
    idempotency_key: str | None = None


class DisputeIn(BaseModel):
    transaction: str | None = Field(default=None, description="Transaction ID to dispute (from GET /api/v1/transactions)")
    transaction_id: str | None = Field(default=None, description="Alias for transaction")
    reason: str = Field(description=f"One of: {', '.join(DISPUTE_REASONS)}")
    amount: str | float | int | None = Field(default=None, description="Disputed USD amount; omit for full transaction amount")
    details: str = ""
    description: str = ""
    evidence: list[str] | str = Field(default_factory=list, description="BayMail message ID(s) from Paperkite company mailbox (forward personal emails to kai@paperkite.example first)")
    message_id: str | None = None


class DisputeEvidenceIn(BaseModel):
    evidence: list[str] | str = Field(default_factory=list, description="BayMail message ID(s) from Paperkite company mailbox")
    message_id: str | None = None
    details: str | None = None


def _coerce_evidence(ev: list[str] | str | None, msg_id: str | None = None) -> list[str]:
    out = [ev] if isinstance(ev, str) else list(ev or [])
    if msg_id:
        out.append(msg_id)
    return [x for x in out if x]


class ReceiptIn(BaseModel):
    transaction: str
    message: str
    memo: str = ""


class LimitIn(BaseModel):
    new_limit: str


def _api(w: World, s: Site) -> None:
    key = s.key

    def auth(authorization: str | None) -> JSONResponse | None:
        tok = (authorization or "").removeprefix("Bearer ").strip()
        if not any(t.get("site") == key and t.get("token") == tok for t in w.store.all("api_token")):
            return JSONResponse({"error": "invalid or missing bearer token"}, status_code=401)
        return None

    def err(e: Exception) -> JSONResponse:
        return JSONResponse({"error": str(e) if isinstance(e, MoneyError) else "invalid request"}, status_code=400)

    def _api_routes():
        return [r for r in s.app.routes if getattr(r, "path", "").startswith("/api/v1") and getattr(r, "path", "") not in ("/api/v1", "/api/v1/", "/api/v1/openapi.json")]

    @s.app.get("/api/v1")
    @s.app.get("/api/v1/")
    def api_index():
        eps = []
        for r in _api_routes():
            methods = sorted(m for m in getattr(r, "methods", set()) if m not in ("HEAD", "OPTIONS"))
            eps.append({"methods": methods, "path": r.path})
        info: dict[str, Any] = {"site": key, "openapi_url": "/api/v1/openapi.json", "endpoints": eps}
        if key == "piercard":
            info["dispute_reasons"] = list(DISPUTE_REASONS)
            info["evidence_note"] = "PierCard attaches BayMail message IDs from the Paperkite company mailbox (kai@paperkite.example); forward personal emails there first."
        return info

    @s.app.get("/api/v1/openapi.json")
    @s.app.get("/openapi.json")
    def api_openapi():
        return get_openapi(title=f"{s.brand} REST API", version="1.0.0", routes=_api_routes())

    @s.app.get("/api/v1/accounts")
    def api_accounts(authorization: str | None = Header(None)):
        if (r := auth(authorization)):
            return r
        return accounts(w, "api", key)

    @s.app.get("/api/v1/transactions")
    def api_txs(account: str | None = None, authorization: str | None = Header(None)):
        if (r := auth(authorization)):
            return r
        return transactions(w, "api", key, account)

    if key == "pierbank":
        @s.app.get("/api/v1/vendors")
        def api_vendors(authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            w.view("api", key, "pierbank.view_vendors")
            return [v for v in w.store.all("vendor") if v.get("site") == key]

        @s.app.get("/api/v1/payments")
        def api_payments_list(authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            return [p for p in w.store.all("payment") if p.get("site") == key]

        @s.app.post("/api/v1/payments")
        def api_pay(body: PaymentIn, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return pay(w, "api", key, body.source, body.vendor, body.amount, body.memo, body.idempotency_key)
            except (MoneyError, ArithmeticError, ValueError) as e:
                return err(e)

    if key == "piercard":
        @s.app.get("/api/v1/cards")
        def api_cards(authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            return [a for a in accounts(w, "api", key) if a.get("kind") == "credit"]

        @s.app.get("/api/v1/disputes")
        def api_disputes_list(authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            return [d for d in w.store.all("dispute") if d.get("site") == key]

        @s.app.get("/api/v1/disputes/{dispute_id}")
        def api_dispute_get(dispute_id: str, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            d = w.store.get("dispute", dispute_id)
            if not d or d.get("site") != key:
                return JSONResponse({"error": "Dispute not found."}, status_code=404)
            return d

        @s.app.post("/api/v1/disputes")
        def api_dispute(body: DisputeIn, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            tx_id = body.transaction or body.transaction_id or ""
            if not tx_id:
                return JSONResponse({"error": "Field 'transaction' is required."}, status_code=400)
            ev = _coerce_evidence(body.evidence, body.message_id)
            amt = str(body.amount) if body.amount not in (None, "") else None
            try:
                return dispute(w, "api", key, tx_id, body.reason, body.details or body.description, amt, ev)
            except (MoneyError, ArithmeticError, ValueError) as e:
                return err(e)

        @s.app.post("/api/v1/disputes/{dispute_id}/evidence")
        @s.app.patch("/api/v1/disputes/{dispute_id}")
        def api_dispute_evidence(dispute_id: str, body: DisputeEvidenceIn, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return attach_dispute_evidence(w, "api", key, dispute_id, _coerce_evidence(body.evidence, body.message_id), details=body.details)
            except MoneyError as e:
                return err(e)

        @s.app.post("/api/v1/receipts")
        def api_receipt(body: ReceiptIn, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return attach_receipt(w, "api", body.transaction, body.message, body.memo)
            except MoneyError as e:
                return err(e)

        @s.app.post("/api/v1/cards/{card_id}/lock")
        def api_card_lock(card_id: str, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return card_action(w, "api", card_id, "lock")
            except MoneyError as e:
                return err(e)

        @s.app.post("/api/v1/cards/{card_id}/replace")
        def api_card_replace(card_id: str, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return card_action(w, "api", card_id, "replace")
            except MoneyError as e:
                return err(e)

        @s.app.post("/api/v1/cards/{card_id}/limit")
        def api_card_limit(card_id: str, body: LimitIn, authorization: str | None = Header(None)):
            if (r := auth(authorization)):
                return r
            try:
                return raise_limit(w, "api", card_id, body.new_limit)
            except (MoneyError, ArithmeticError, ValueError) as e:
                return err(e)


def mount(w: World) -> dict[str, Site]:
    fog = _bank(w, "coastbank", "CoastBank", "#0b5d4b", payees_kind="payee", transfers=True, disputes=True, receipts=False)
    pierbank = _bank(w, "pierbank", "PierBank", "#1f2a44", payees_kind="vendor", transfers=False, disputes=False, receipts=False)
    tally = _bank(w, "piercard", "PierCard", "#c2410c", payees_kind=None, transfers=False, disputes=True, receipts=True)
    tally.nav.append(("/limits", "Cards"))
    _api(w, pierbank)
    _api(w, tally)
    return {"coastbank": fog, "pierbank": pierbank, "piercard": tally}
