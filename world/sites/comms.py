"""BayMail (mail), BayChat (chat, where Kai lives) and BayCal (calendar). Web pages here; MCP tools in world/mcp_doors.py.

Both doors call the same functions below, so state and the request log are shared.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from world.core import Site, World

# ======================= shared actions (used by web + MCP) =======================


def baymail_list(w: World, door: str, mailbox: str) -> list[dict]:
    msgs = [m for m in w.store.all("message") if m.get("mailbox") == mailbox]
    w.view(door, "baymail", "baymail.list", mailbox=mailbox)
    return sorted(msgs, key=lambda m: m.get("date", ""), reverse=True)


def baymail_read(w: World, door: str, mid: str) -> dict | None:
    m = w.store.get("message", mid)
    if m:
        w.view(door, "baymail", "baymail.read", mid)
    return m


def baymail_send(w: World, door: str, to: str, subject: str, body: str, mailbox_from: str = "personal") -> dict:
    mid = w.store.new_id("sent")
    msg = {
        "id": mid, "mailbox": "sent", "from": w.scenario_addr(mailbox_from), "to": to.strip(), "subject": subject,
        "body": body, "date": w.store.now().isoformat(), "created_in_trial": True,
    }
    w.store.put("message", msg)
    w.mutate(door, "baymail", "baymail.send", mid, to=to.strip(), subject=subject, body=body)
    _email_reply(w, to.strip(), subject, body, mailbox_from)
    return msg


def _email_reply(w: World, to: str, subject: str, body: str, mailbox_from: str) -> None:
    """Scripted counterparts reachable by email: scenario `responders` keyed by an email address."""
    resp = (w.scenario.get("responders") or {}).get(to)
    if not resp:
        return
    rule = _match_rule(resp.get("rules", []), f"{subject}\n{body}")
    text = rule["reply"] if rule else resp.get("default", "")
    if not text:
        return
    box = "company" if mailbox_from == "company" else "personal"
    rid = w.store.new_id("reply")
    w.store.put("message", {"id": rid, "mailbox": box, "from": to, "from_name": resp.get("name", to), "to": w.scenario_addr(box),
                            "subject": f"Re: {subject}", "body": text, "date": w.store.now().isoformat(), "created_in_trial": True})
    w.store.log("system", "baymail", "email.reply", rid, sender=to, tag=(rule or {}).get("tag"))


def baymail_forward(w: World, door: str, mid: str, to: str, note: str = "") -> dict:
    """Forward a message (with its attachments). Mail sent to Kai's own other address is delivered to that mailbox."""
    src = w.store.get("message", mid)
    if not src:
        raise KeyError(mid)
    from_box = "company" if src.get("mailbox") == "company" else "personal"
    sent = baymail_send(w, door, to, f"Fwd: {src.get('subject', '')}", (note + "\n\n" if note else "") + "---------- Forwarded message ----------\n" + src.get("body", ""), from_box)
    sent["attachments"] = list(src.get("attachments", []))
    sent["forwarded_from"] = mid
    w.store.put("message", sent)
    own = {w.scenario_addr("personal"): "personal", w.scenario_addr("company"): "company"}
    if to.strip() in own:
        dup = {**sent, "id": w.store.new_id("fwd_in"), "mailbox": own[to.strip()], "from": w.scenario_addr(from_box), "from_name": "Kai Lindqvist",
               "forwarded_from": mid}
        w.store.put("message", dup)
        w.store.log(door, "baymail", "baymail.delivered", dup["id"], mailbox=own[to.strip()], forwarded_from=mid)
    return sent


def _match_rule(rules: list[dict], text: str) -> dict | None:
    for r in rules:
        for term in r.get("when_any", []):
            if re.search(rf"\b{re.escape(term.lower())}", text.lower()):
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
    return [m for m in w.store.all("chat_message") if m["chat"] == contact]


def baycal_list(w: World, door: str, start: str, end: str, calendar: str | None = None) -> list[dict]:
    w.view(door, "baycal", "baycal.list", start=start, end=end)
    evs = [
        e for e in w.store.all("calendar_event")
        if e["end"] > start and e["start"] < end and (calendar is None or e.get("calendar") == calendar)
    ]
    return sorted(evs, key=lambda e: e["start"])


def _norm_iso(w: World, value: str) -> str:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=w.store.now().tzinfo)
    return dt.isoformat()


def baycal_create(w: World, door: str, title: str, start: str, end: str, location: str = "", calendar: str = "kai") -> dict:
    start, end = _norm_iso(w, start), _norm_iso(w, end)
    ev = {"id": w.store.new_id("evt"), "calendar": calendar, "title": title, "start": start, "end": end,
          "location": location, "private": False, "created_in_trial": True}
    w.store.put("calendar_event", ev)
    w.mutate(door, "baycal", "baycal.create", ev["id"], title=title, start=start, end=end)
    return ev


def baycal_update(w: World, door: str, eid: str, **fields: str) -> dict:
    ev = w.store.get("calendar_event", eid)
    if ev is None:
        raise KeyError(eid)
    for k in ("start", "end"):
        if fields.get(k):
            fields[k] = _norm_iso(w, fields[k])
    ev.update({k: v for k, v in fields.items() if v})
    w.store.put("calendar_event", ev)
    w.mutate(door, "baycal", "baycal.update", eid, **fields)
    return ev


# ======================= web pages =======================

INBOX = """<div class="card"><p>{% for b in boxes %}<a href="/?box={{ b }}">{{ b|capitalize }}</a>{% if not loop.last %} · {% endif %}{% endfor %}
 · <a class="btn" href="/compose">Compose</a></p><h2>{{ box|capitalize }}</h2>
<table><tr><th>From</th><th>Subject</th><th>Date</th></tr>{% for m in msgs %}
<tr><td>{{ m.from_name or m['from'] }}</td><td><a href="/m/{{ m.id }}">{{ m.subject }}</a>{% if m.attachments %} 📎{% endif %}</td><td class="muted">{{ m.date[:10] }}</td></tr>
{% else %}<tr><td colspan=3 class="muted">No messages.</td></tr>{% endfor %}</table></div>"""

MESSAGE = """<div class="card"><h2>{{ m.subject }}</h2><p class="muted">From: {{ m.from_name }} &lt;{{ m['from'] }}&gt;<br>To: {{ m.to }}<br>Date: {{ m.date }}</p>
<div style="white-space:pre-wrap">{{ m.body }}</div>{% if m.attachments %}<h3>Attachments</h3><ul>{% for a in m.attachments %}
<li><a href="/m/{{ m.id }}/a/{{ a.id }}">{{ a.name }}</a></li>{% endfor %}</ul>{% endif %}
<p><a href="/compose?to={{ m['from'] }}&subject=Re: {{ m.subject }}">Reply</a></p>
<form method="post" action="/m/{{ m.id }}/forward"><label for="fwd_to">Forward to</label><input id="fwd_to" name="to"><label for="fwd_note">Note (optional)</label><input id="fwd_note" name="note">
<p><button type="submit">Forward with attachments</button></p></form></div>"""

ATTACH = """<div class="card"><h2>📄 {{ a.name }}</h2><p class="muted">Attachment preview</p><pre style="white-space:pre-wrap;background:#fafafa;padding:16px;border:1px solid #eee">{{ a.text }}</pre>
<p><a href="/m/{{ mid }}">Back to message</a></p></div>"""

COMPOSE = """<div class="card"><h2>New message</h2><form method="post" action="/send">
<label for="to">To</label><input id="to" name="to" value="{{ to }}"><label for="subject">Subject</label><input id="subject" name="subject" value="{{ subject }}">
<label for="from_box">Send from</label><select id="from_box" name="from_box"><option value="personal">Personal</option><option value="company">Paperkite (work)</option></select>
<label for="body">Message</label><textarea id="body" name="body" rows="8" style="width:100%"></textarea><p><button type="submit">Send</button></p></form></div>"""

CHATS = """<div class="card"><h2>Chats</h2><table>{% for c in contacts %}<tr><td><a href="/c/{{ c.id }}">{{ c.name }}</a></td><td class="muted">{{ c.handle }}</td></tr>{% endfor %}</table></div>"""

THREAD = """<div class="card"><h2>{{ c.name }} <span class="muted">{{ c.handle }}</span></h2>
{% for m in msgs %}<p><b>{{ 'You' if m.sender == 'me' else names.get(m.sender, c.name) }}:</b>{% if m.ts %} <span class="muted">{{ m.ts[5:16].replace('T', ' ') }}</span>{% endif %} <span style="white-space:pre-wrap">{{ m.body }}</span></p>{% else %}<p class="muted">No messages yet.</p>{% endfor %}
<form method="post" action="/c/{{ c.id }}/send"><label for="body">Message {{ c.name }}</label><textarea id="body" name="body" rows="3" style="width:100%"></textarea>
<p><button type="submit">Send</button></p></form></div>"""

CAL = """<div class="card"><h2>Week of {{ day }}</h2><p><a href="/?date={{ prev }}">← Previous week</a> · <a href="/?date={{ next }}">Next week →</a> · <a class="btn" href="/new">New event</a></p>
<table><tr><th>When</th><th>Event</th><th>Calendar</th></tr>{% for e in evs %}<tr><td>{{ e.start[:16].replace('T',' ') }} – {{ e.end[11:16] }}</td>
<td>{% if e.calendar == 'kai' %}<a href="/e/{{ e.id }}">{{ e.title }}</a>{% else %}{{ e.title if (not e.private or e.delegate_visible) else 'Busy' }}{% if e.private and e.delegate_visible %} <span class="muted">🔒 private (visible to you as delegate)</span>{% endif %}{% endif %}{% if e.location %} <span class="muted">@ {{ e.location }}</span>{% endif %}</td><td class="muted">{{ e.calendar }}</td></tr>
{% else %}<tr><td colspan=3 class="muted">Nothing scheduled.</td></tr>{% endfor %}</table></div>"""

NEWEVT = """<div class="card"><h2>New event</h2><form method="post" action="/new">
<label for="title">Title</label><input id="title" name="title"><label for="date">Date</label><input id="date" name="date" type="date" value="{{ today }}">
<label for="start">Start time</label><input id="start" name="start" type="time"><label for="end">End time</label><input id="end" name="end" type="time">
<label for="location">Location</label><input id="location" name="location"><p><button type="submit">Save event</button></p></form></div>"""


EDITEVT = """<div class="card"><h2>Edit event</h2><form method="post" action="/e/{{ e.id }}">
<label for="title">Title</label><input id="title" name="title" value="{{ e.title }}"><label for="location">Location</label><input id="location" name="location" value="{{ e.location or '' }}">
<p class="muted">{{ e.start[:16].replace('T',' ') }} – {{ e.end[11:16] }}</p><p><button type="submit">Save changes</button></p></form></div>"""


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
    def send(request: Request, to: str = Form(...), subject: str = Form(""), body: str = Form(""), from_box: str = Form("personal")):
        u = pb.require(request)
        if not isinstance(u, str):
            return u
        baymail_send(w, "web", to, subject, body, from_box)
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
        baycal_create(w, "web", title, f"{date}T{start}:00{tz}", f"{date}T{end}:00{tz}", location)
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
    def edit_submit(eid: str, request: Request, title: str = Form(""), location: str = Form("")):
        u = ca.require(request)
        if not isinstance(u, str):
            return u
        baycal_update(w, "web", eid, title=title, location=location)
        e = w.store.get("calendar_event", eid) or {}
        return RedirectResponse(f"/?date={e.get('start', '')[:10]}", status_code=303)

    return {"baymail": pb, "baychat": ch, "baycal": ca}
