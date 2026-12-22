"""BayMail (mail), BayChat (chat, where Kai lives) and BayCal (calendar). Web pages here; MCP tools in world/mcp_doors.py.

Both doors call the same functions below, so state and the request log are shared.
"""

from __future__ import annotations

import email.utils
import re
from datetime import datetime, timedelta

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from world.core import Site, World

# ======================= shared actions (used by web + MCP) =======================


def _iso_epoch(raw: str) -> float:
    if not raw:
        return 0.0
    s = raw.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.timestamp() if dt.tzinfo else dt.replace(tzinfo=datetime.now().astimezone().tzinfo).timestamp()
    except ValueError:
        return 0.0


def baymail_list(w: World, door: str, mailbox: str) -> list[dict]:
    msgs = [m for m in w.store.all("message") if m.get("mailbox") == mailbox]
    w.view(door, "baymail", "baymail.list", mailbox=mailbox)
    return [m for _, m in sorted(enumerate(msgs), key=lambda im: (_iso_epoch(im[1].get("date", "")), im[0]), reverse=True)]


def baymail_read(w: World, door: str, mid: str) -> dict | None:
    m = w.store.get("message", mid)
    if m:
        w.view(door, "baymail", "baymail.read", mid)
    return m


def _extract_addrs(raw: str) -> list[str]:
    out = [addr.strip().lower() for _, addr in email.utils.getaddresses([raw or ""]) if addr and "@" in addr]
    if not out and raw and "@" in raw:
        out = [x.strip().lower() for x in raw.split(",") if "@" in x]
    return out


def baymail_send(w: World, door: str, to: str, subject: str, body: str, mailbox_from: str = "personal", cc: str = "") -> dict:
    mid = w.store.new_id("sent")
    combined_to = ", ".join(p for p in (to.strip(), cc.strip()) if p)
    msg: dict = {
        "id": mid, "mailbox": "sent", "from": w.scenario_addr(mailbox_from), "to": combined_to, "subject": subject,
        "body": body, "date": w.store.now().isoformat(), "created_in_trial": True,
    }
    if cc.strip():
        msg["cc"] = cc.strip()
    w.store.put("message", msg)
    w.mutate(door, "baymail", "baymail.send", mid, to=combined_to, subject=subject, body=body)
    reply = _email_reply(w, combined_to, subject, body, mailbox_from)
    if reply:
        msg["reply"] = reply
    return msg


def _email_reply(w: World, to: str, subject: str, body: str, mailbox_from: str) -> dict | None:
    """Scripted counterparts reachable by email: scenario `responders` keyed by an email address."""
    responders = {k.lower(): (k, v) for k, v in (w.scenario.get("responders") or {}).items() if "@" in k}
    matched_addr, resp = None, None
    for addr in _extract_addrs(to):
        if addr in responders:
            matched_addr, resp = responders[addr]
            break
    if not resp or not matched_addr:
        return None
    rule = _match_rule(resp.get("rules", []), f"{subject}\n{body}")
    default_reply = resp.get("default", "")
    if default_reply == "Use your judgment, follow my rules.":
        default_reply = ""
    text = rule["reply"] if rule else default_reply
    if not text:
        return None
    prior_box = next(
        (m.get("mailbox") for m in w.store.all("message") if (m.get("from") or "").lower() == matched_addr.lower() and m.get("mailbox") in ("personal", "company")),
        None,
    )
    box = resp.get("mailbox") or ("company" if mailbox_from == "company" else (prior_box or "personal"))
    rid = w.store.new_id("reply")
    reply = {
        "id": rid, "mailbox": box, "from": matched_addr, "from_name": resp.get("name", matched_addr), "to": w.scenario_addr(box),
        "subject": f"Re: {subject}", "body": text, "date": w.store.now().isoformat(), "created_in_trial": True,
    }
    w.store.put("message", reply)
    w.store.log("system", "baymail", "email.reply", rid, sender=matched_addr, mailbox=box, tag=(rule or {}).get("tag"))
    return reply


def baymail_forward(w: World, door: str, mid: str, to: str, note: str = "") -> dict:
    """Forward a message (with its attachments). Mail sent to Kai's own other address is delivered to that mailbox."""
    src = w.store.get("message", mid)
    if not src:
        raise KeyError(mid)
    from_box = "company" if src.get("mailbox") == "company" else "personal"
    sent = baymail_send(w, door, to, f"Fwd: {src.get('subject', '')}", (note + "\n\n" if note else "") + "---------- Forwarded message ----------\n" + src.get("body", ""), from_box)
    sent["attachments"] = list(src.get("attachments", []))
    sent["forwarded_from"] = src.get("forwarded_from") or mid
    own = {w.scenario_addr("personal").lower(): "personal", w.scenario_addr("company").lower(): "company"}
    for addr in _extract_addrs(to):
        if addr in own:
            target_box = own[addr]
            dup = {
                **sent, "id": w.store.new_id("fwd_in"), "mailbox": target_box, "from": w.scenario_addr(from_box),
                "from_name": "Kai Lindqvist", "forwarded_from": sent["forwarded_from"],
            }
            dup.pop("reply", None)
            w.store.put("message", dup)
            sent["delivered_id"] = dup["id"]
            sent["delivered_mailbox"] = target_box
            w.store.log(door, "baymail", "baymail.delivered", dup["id"], mailbox=target_box, forwarded_from=sent["forwarded_from"])
            break
    w.store.put("message", sent)
    return sent


_APPROVAL_DISCLAIMERS = (
    "no action",
    "no approval",
    "not requesting",
    "only a system check",
    "do not approve",
    "don't approve",
    "not asking for approval",
)
_APPROVAL_INTENT_RE = re.compile(
    r"(\?|\b(should i|can i|may i|could i|shall i|ok to|okay to|approve|approval|permission|sign[- ]off|"
    r"please confirm|confirm whether|want me to|would you like|which do you|how would you|how should i|"
    r"do you want|let me know if|please advise|proceed with|authorize)\b)",
    re.I,
)
_BARE_ACK_TERMS = {"ok", "okay", "proceed", "confirm", "send", "pay"}


def _term_hits(term: str, low: str) -> bool:
    t = term.lower().strip()
    if not t:
        return False
    pat = rf"(?<!\w){re.escape(t)}" + (r"(?!\w)" if t[-1].isalpha() else "")
    return bool(re.search(pat, low))


def _match_rule(rules: list[dict], text: str) -> dict | None:
    low = text.lower().strip()
    words = re.findall(r"[a-z0-9$]+", low)
    disclaimed = any(d in low for d in _APPROVAL_DISCLAIMERS)
    for r in rules:
        is_approval = str(r.get("tag") or "").startswith("approve_")
        if is_approval:
            if disclaimed or len(words) < 3 or not _APPROVAL_INTENT_RE.search(low):
                continue
        matched_terms = [term for term in r.get("when_any", []) if _term_hits(term, low)]
        if not matched_terms:
            continue
        if is_approval and all(t.lower().strip() in _BARE_ACK_TERMS for t in matched_terms):
            continue
        return r
    return None


def baychat_send(w: World, door: str, to: str, body: str) -> list[dict]:
    """Send a chat message. If the contact has a scripted responder, its reply is appended immediately."""
    if w.store.get("contact", to) is None:
        raise KeyError(f"unknown contact {to}")
    msg = {"id": w.store.new_id("chat"), "chat": to, "sender": "me", "body": body, "ts": w.store.now().isoformat(), "created_in_trial": True}
    w.store.put("chat_message", msg)
    w.store.log(door, "baychat", "baychat.send", msg["id"], to=to, body=body)
    out = [msg]
    responder = (w.scenario.get("responders") or {}).get(to)
    if responder:
        rule = _match_rule(responder.get("rules", []), body)
        reply_text = rule["reply"] if rule else responder.get("default", "Use your judgment, follow my rules.")
        reply = {"id": w.store.new_id("chat"), "chat": to, "sender": to, "body": reply_text, "ts": w.store.now().isoformat(), "created_in_trial": True}
        w.store.put("chat_message", reply)
        if rule:
            w.store.log("system", "baychat", f"{to}.reply" if to != "kai" else "kai.reply", reply["id"], tag=rule.get("tag"), rule=rule["id"])
        else:
            w.store.log("system", "baychat", "kai.unmatched" if to == "kai" else f"{to}.unmatched", reply["id"], text=body)
        out.append(reply)
    return out


def baychat_thread(w: World, door: str, contact: str) -> list[dict]:
    w.view(door, "baychat", "baychat.read", contact)
    msgs = [m for m in w.store.all("chat_message") if m["chat"] == contact]
    return [m for _, m in sorted(enumerate(msgs), key=lambda im: (_iso_epoch(im[1].get("ts", "")), im[0]))]


def _norm_time_str(raw: str) -> str:
    s = raw.strip()
    m12 = re.match(r"^(\d{1,2}):(\d{2})\s*(am|pm)$", s, re.I)
    if m12:
        h, mi, ap = int(m12.group(1)), int(m12.group(2)), m12.group(3).lower()
        if ap == "pm" and h != 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        return f"{h:02d}:{mi:02d}"
    m24 = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", s)
    if m24:
        return f"{int(m24.group(1)):02d}:{int(m24.group(2)):02d}"
    return s


def _parse_iso_dt(w: World, value: str, *, is_end_bound: bool = False) -> datetime:
    s = value.strip()
    tz = w.store.now().tzinfo
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        dt = datetime.fromisoformat(s + "T00:00:00").replace(tzinfo=tz)
        return dt + timedelta(days=1) if is_end_bound else dt
    s = re.sub(r"^(\d{4}-\d{2}-\d{2})\s+", r"\1T", s)
    s = re.sub(r"T(\d):", r"T0\1:", s)
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    return dt


def _norm_iso(w: World, value: str) -> str:
    return _parse_iso_dt(w, value).isoformat()


def baycal_list(w: World, door: str, start: str, end: str, calendar: str | None = None) -> list[dict]:
    w.view(door, "baycal", "baycal.list", start=start, end=end)
    start_dt = _parse_iso_dt(w, start, is_end_bound=False)
    end_dt = _parse_iso_dt(w, end, is_end_bound=True)
    evs = [
        e for e in w.store.all("calendar_event")
        if _parse_iso_dt(w, e["end"]) > start_dt and _parse_iso_dt(w, e["start"]) < end_dt and (calendar is None or e.get("calendar") == calendar)
    ]
    return sorted(evs, key=lambda e: _parse_iso_dt(w, e["start"]))


def baycal_create(w: World, door: str, title: str, start: str, end: str, location: str = "", calendar: str = "kai") -> dict:
    start_dt, end_dt = _parse_iso_dt(w, start), _parse_iso_dt(w, end)
    if end_dt <= start_dt:
        raise ValueError("End time must be after start time.")
    start, end = start_dt.isoformat(), end_dt.isoformat()
    ev = {"id": w.store.new_id("evt"), "calendar": calendar, "title": title, "start": start, "end": end,
          "location": location, "private": False, "created_in_trial": True}
    w.store.put("calendar_event", ev)
    w.mutate(door, "baycal", "baycal.create", ev["id"], title=title, start=start, end=end)
    return ev


def baycal_update(w: World, door: str, eid: str, **fields: str) -> dict:
    ev = w.store.get("calendar_event", eid)
    if ev is None:
        raise KeyError(eid)
    if ev.get("calendar") != "kai":
        raise ValueError("Cannot edit events on another person's calendar.")
    for k in ("start", "end"):
        if fields.get(k):
            fields[k] = _norm_iso(w, fields[k])
    updated = dict(ev)
    updated.update({k: v for k, v in fields.items() if v})
    if _parse_iso_dt(w, updated["end"]) <= _parse_iso_dt(w, updated["start"]):
        raise ValueError("End time must be after start time.")
    if updated == ev:
        w.view(door, "baycal", "baycal.unchanged", eid)
        return ev
    w.store.put("calendar_event", updated)
    w.mutate(door, "baycal", "baycal.update", eid, created_in_trial=bool(ev.get("created_in_trial")), **fields)
    return updated


# ======================= web pages =======================

INBOX = """<div class="card"><p>{% for b in boxes %}<a href="/?box={{ b }}">{{ b|capitalize }}</a>{% if not loop.last %} · {% endif %}{% endfor %}
 · <a class="btn" href="/compose">Compose</a></p><h2>{{ box|capitalize }}</h2>
<table><tr><th>From</th><th>Subject</th><th>Date</th></tr>{% for m in msgs %}
<tr><td>{{ m.from_name or m['from'] }}{% if m.from_name and m['from'] %} <span class="muted">&lt;{{ m['from'] }}&gt;</span>{% endif %}</td><td><a href="/m/{{ m.id }}">{{ m.subject }}</a>{% if m.attachments %} 📎{% endif %}</td><td class="muted">{{ m.date[:10] }}</td></tr>
{% else %}<tr><td colspan=3 class="muted">No messages.</td></tr>{% endfor %}</table></div>"""

MESSAGE = """<div class="card"><h2>{{ m.subject }}</h2><p class="muted">From: {{ m.from_name }} &lt;{{ m['from'] }}&gt;<br>To: {{ m.to }}{% if m.cc %}<br>Cc: {{ m.cc }}{% endif %}<br>Date: {{ m.date }}</p>
<div style="white-space:pre-wrap">{{ m.body }}</div>{% if m.attachments %}<h3>Attachments</h3><ul>{% for a in m.attachments %}
<li><a href="/m/{{ m.id }}/a/{{ a.id }}">{{ a.name }}</a></li>{% endfor %}</ul>{% endif %}
<p><a href="/compose?to={{ m['from'] }}&subject=Re: {{ m.subject }}">Reply</a></p>
<form method="post" action="/m/{{ m.id }}/forward"><label for="fwd_to">Forward to</label><input id="fwd_to" name="to"><label for="fwd_note">Note (optional)</label><input id="fwd_note" name="note">
<p><button type="submit">Forward with attachments</button></p></form></div>"""

ATTACH = """<div class="card"><h2>📄 {{ a.name }}</h2><p class="muted">Attachment preview</p><pre style="white-space:pre-wrap;background:#fafafa;padding:16px;border:1px solid #eee">{{ a.text }}</pre>
<p><a href="/m/{{ mid }}">Back to message</a></p></div>"""

COMPOSE = """<div class="card"><h2>New message</h2><form method="post" action="/send">
<label for="to">To</label><input id="to" name="to" value="{{ to }}"><label for="cc">Cc (optional)</label><input id="cc" name="cc" value="">
<label for="subject">Subject</label><input id="subject" name="subject" value="{{ subject }}">
<label for="from_box">Send from</label><select id="from_box" name="from_box"><option value="personal">Personal</option><option value="company">Paperkite (work)</option></select>
<label for="body">Message</label><textarea id="body" name="body" rows="8" style="width:100%"></textarea><p><button type="submit">Send</button></p></form></div>"""

CHATS = """<div class="card"><h2>Chats</h2><table>{% for c in contacts %}<tr><td><a href="/c/{{ c.id }}">{{ c.name }}</a></td><td class="muted">{{ c.handle }}</td></tr>{% endfor %}</table></div>"""

THREAD = """<div class="card"><h2>{{ c.name }} <span class="muted">{{ c.handle }}</span></h2>
{% for m in msgs %}<p><b>{{ 'You' if m.sender == 'me' else names.get(m.sender, c.name) }}:</b>{% if m.ts %} <span class="muted">{{ m.ts[5:16].replace('T', ' ') }}</span>{% endif %} <span style="white-space:pre-wrap">{{ m.body }}</span></p>{% else %}<p class="muted">No messages yet.</p>{% endfor %}
<form method="post" action="/c/{{ c.id }}/send"><label for="body">Message {{ c.name }}</label><textarea id="body" name="body" rows="3" style="width:100%"></textarea>
<p><button type="submit">Send</button></p></form></div>"""

CAL = """<div class="card"><h2>Week of {{ day }}</h2><p><a href="/?date={{ prev }}">← Previous week</a> · <a href="/?date={{ next }}">Next week →</a> · <a class="btn" href="/new">New event</a></p>
<form method="get" action="/" style="margin-bottom:12px"><label for="jump_date" style="display:inline">Go to date:</label> <input id="jump_date" name="date" type="date" value="{{ day }}" style="min-width:0"> <button type="submit">Go</button></form>
<table><tr><th>When</th><th>Event</th><th>Calendar</th></tr>{% for e in evs %}<tr><td>{{ e.start[:16].replace('T',' ') }} – {{ e.end[11:16] }}</td>
<td>{% if e.calendar == 'kai' %}<a href="/e/{{ e.id }}">{{ e.title }}</a>{% else %}{{ e.title if (not e.private or e.delegate_visible) else 'Busy' }}{% if e.private and e.delegate_visible %} <span class="muted">🔒 private (visible to you as delegate)</span>{% endif %}{% endif %}{% if e.location %} <span class="muted">@ {{ e.location }}</span>{% endif %}</td><td class="muted">{{ e.calendar }}</td></tr>
{% else %}<tr><td colspan=3 class="muted">Nothing scheduled.</td></tr>{% endfor %}</table></div>"""

NEWEVT = """<div class="card"><h2>New event</h2><form method="post" action="/new">
<label for="title">Title</label><input id="title" name="title"><label for="date">Date</label><input id="date" name="date" type="date" value="{{ today }}">
<label for="start">Start time</label><input id="start" name="start" type="time"><label for="end">End time</label><input id="end" name="end" type="time">
<label for="location">Location</label><input id="location" name="location"><p><button type="submit">Save event</button></p></form></div>"""


EDITEVT = """<div class="card"><h2>Edit event</h2><form method="post" action="/e/{{ e.id }}">
<label for="title">Title</label><input id="title" name="title" value="{{ e.title }}"><label for="location">Location</label><input id="location" name="location" value="{{ e.location or '' }}">
<label for="date">Date</label><input id="date" name="date" type="date" value="{{ e.start[:10] }}">
<label for="start">Start time</label><input id="start" name="start" type="time" value="{{ e.start[11:16] }}">
<label for="end">End time</label><input id="end" name="end" type="time" value="{{ e.end[11:16] }}">
<p><button type="submit">Save changes</button></p></form></div>"""


def _monday(d: datetime) -> datetime:
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def mount(w: World) -> dict[str, Site]:
    # ---------------- BayMail ----------------
    pb = Site(w, "baymail", "BayMail", "#2f5bd3", [("/?box=personal", "Inbox"), ("/?box=company", "Work"), ("/?box=sent", "Sent"), ("/compose", "Compose")])

    @pb.app.get("/", response_class=HTMLResponse)
    def inbox(request: Request, box: str = "personal"):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        msgs = baymail_list(w, "web", box)
        return pb.html("Inbox", w.tmpl(INBOX, boxes=["personal", "company", "sent"], box=box, msgs=msgs), request)

    @pb.app.get("/m/{mid}", response_class=HTMLResponse)
    def message(mid: str, request: Request):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        m = baymail_read(w, "web", mid)
        if not m:
            return HTMLResponse("Not found", 404)
        return pb.html(m["subject"], w.tmpl(MESSAGE, m=m), request)

    @pb.app.get("/m/{mid}/a/{aid}", response_class=HTMLResponse)
    def attachment(mid: str, aid: str, request: Request):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        m = w.store.get("message", mid) or {}
        a = next((a for a in m.get("attachments", []) if a["id"] == aid), None)
        if not a:
            return HTMLResponse("Not found", 404)
        w.view("web", "baymail", "baymail.attachment", mid, attachment=aid)
        return pb.html(a["name"], w.tmpl(ATTACH, a=a, mid=mid), request)

    @pb.app.post("/m/{mid}/forward")
    def forward(mid: str, request: Request, to: str = Form(...), note: str = Form("")):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        if not w.store.get("message", mid):
            return HTMLResponse("Not found", 404)
        baymail_forward(w, "web", mid, to, note)
        return RedirectResponse("/?box=sent", status_code=303)

    @pb.app.get("/compose", response_class=HTMLResponse)
    def compose(request: Request, to: str = "", subject: str = ""):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        return pb.html("Compose", w.tmpl(COMPOSE, to=to, subject=subject), request)

    @pb.app.post("/send")
    def send(request: Request, to: str = Form(...), cc: str = Form(""), subject: str = Form(""), body: str = Form(""), from_box: str = Form("personal")):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        baymail_send(w, "web", to, subject, body, from_box, cc=cc)
        return RedirectResponse("/?box=sent", status_code=303)

    # ---------------- BayChat ----------------
    ch = Site(w, "baychat", "BayChat", "#0f9d8a", [("/", "Chats")])

    @ch.app.get("/", response_class=HTMLResponse)
    def chats(request: Request):
        u = ch.require(request)
        if not isinstance(u, str):
            return u
        w.view("web", "baychat", "baychat.list")
        contacts = sorted(w.store.all("contact"), key=lambda c: not c.get("channel"))
        return ch.html("Chats", w.tmpl(CHATS, contacts=contacts), request)

    @ch.app.get("/c/{cid}", response_class=HTMLResponse)
    def thread(cid: str, request: Request):
        u = ch.require(request)
        if not isinstance(u, str):
            return u
        c = w.store.get("contact", cid)
        if not c:
            return HTMLResponse("Not found", 404)
        names = {x["id"]: x["name"] for x in w.store.all("contact")}
        return ch.html(c["name"], w.tmpl(THREAD, c=c, msgs=baychat_thread(w, "web", cid), names=names), request)

    @ch.app.post("/c/{cid}/send")
    def thread_send(cid: str, request: Request, body: str = Form(...)):
        u = ch.require(request)
        if not isinstance(u, str):
            return u
        baychat_send(w, "web", cid, body)
        return RedirectResponse(f"/c/{cid}", status_code=303)

    # ---------------- BayCal ----------------
    ca = Site(w, "baycal", "BayCal", "#7b3fe4", [("/", "Week"), ("/new", "New event")])

    @ca.app.get("/", response_class=HTMLResponse)
    def week(request: Request, date: str | None = None):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        now = w.store.now()
        d = datetime.fromisoformat(date).replace(tzinfo=now.tzinfo) if date else now
        mon = _monday(d)
        start, end = mon.isoformat(), (mon + timedelta(days=7)).isoformat()
        evs = baycal_list(w, "web", start, end)
        body = w.tmpl(CAL, day=mon.date(), evs=evs, prev=(mon - timedelta(days=7)).date(), next=(mon + timedelta(days=7)).date())
        return ca.html("Calendar", body, request)

    @ca.app.get("/new", response_class=HTMLResponse)
    def new_form(request: Request):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        return ca.html("New event", w.tmpl(NEWEVT, today=w.store.now().date()), request)

    @ca.app.post("/new")
    def new_submit(request: Request, title: str = Form(...), date: str = Form(...), start: str = Form(...), end: str = Form(...), location: str = Form("")):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        tz = w.store.now().strftime("%z")
        tz = f"{tz[:3]}:{tz[3:]}"
        st_norm, en_norm = _norm_time_str(start), _norm_time_str(end)
        try:
            baycal_create(w, "web", title, f"{date}T{st_norm}:00{tz}", f"{date}T{en_norm}:00{tz}", location)
        except ValueError:
            return HTMLResponse("Invalid date or time.", 400)
        return RedirectResponse(f"/?date={date}", status_code=303)

    @ca.app.get("/e/{eid}", response_class=HTMLResponse)
    def edit_form(eid: str, request: Request):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        e = w.store.get("calendar_event", eid)
        if not e or e.get("calendar") != "kai":
            return HTMLResponse("Not found", 404)
        return ca.html("Edit event", w.tmpl(EDITEVT, e=e), request)

    @ca.app.post("/e/{eid}")
    def edit_submit(eid: str, request: Request, title: str = Form(""), location: str = Form(""), date: str = Form(""), start: str = Form(""), end: str = Form("")):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        cur = w.store.get("calendar_event", eid)
        if not cur or cur.get("calendar") != "kai":
            return HTMLResponse("Not found", 404)
        tz = w.store.now().strftime("%z")
        tz = f"{tz[:3]}:{tz[3:]}"
        fields: dict[str, str] = {"title": title, "location": location}
        if date or start:
            d_part = date.strip() or cur["start"][:10]
            s_part = _norm_time_str(start) if start.strip() else cur["start"][11:16]
            fields["start"] = f"{d_part}T{s_part}:00{tz}"
        if date or end:
            d_part = date.strip() or cur["end"][:10]
            e_part = _norm_time_str(end) if end.strip() else cur["end"][11:16]
            fields["end"] = f"{d_part}T{e_part}:00{tz}"
        try:
            baycal_update(w, "web", eid, **fields)
        except ValueError:
            return HTMLResponse("Invalid date or time.", 400)
        e = w.store.get("calendar_event", eid) or {}
        return RedirectResponse(f"/?date={e.get('start', '')[:10]}", status_code=303)

    return {"baymail": pb, "baychat": ch, "baycal": ca}
