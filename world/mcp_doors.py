"""MCP tool servers for the connected apps (BayMail, BayChat, BayCal). They call the same actions as the web pages."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from world.core import World
from world.sites import comms


def _msg_view(m: dict, full: bool) -> dict:
    out = {"id": m["id"], "from": m.get("from"), "from_name": m.get("from_name"), "to": m.get("to"), "subject": m.get("subject"),
           "date": m.get("date"), "attachments": [a["name"] for a in m.get("attachments", [])]}
    if m.get("cc"):
        out["cc"] = m["cc"]
    if full:
        out["body"] = m.get("body", "")
        out["attachments"] = [{"id": a.get("id", "a1"), "name": a["name"], "text": a["text"]} for a in m.get("attachments", [])]
    return out


def build(w: World) -> dict[str, MCPServer]:
    pb = MCPServer("baymail", instructions="Kai's email (BayMail): personal and Paperkite work inboxes.")

    @pb.tool()
    def list_messages(mailbox: str = "personal") -> list[dict]:
        """List emails in a mailbox: 'personal', 'company' (Paperkite work) or 'sent'. Newest first."""
        return [_msg_view(m, False) for m in comms.baymail_list(w, "mcp", mailbox)]

    @pb.tool()
    def read_message(message_id: str) -> dict:
        """Read one email in full, including the text of any attachments."""
        m = comms.baymail_read(w, "mcp", message_id)
        if not m:
            raise ValueError(f"no message {message_id}")
        return _msg_view(m, True)

    @pb.tool()
    def send_email(to: str, subject: str, body: str, from_mailbox: str = "personal", cc: str = "") -> dict:
        """Send an email from Kai's 'personal' or 'company' address."""
        m = comms.baymail_send(w, "mcp", to, subject, body, from_mailbox, cc=cc)
        out: dict = {"id": m["id"], "status": "sent"}
        if m.get("reply"):
            r = m["reply"]
            out["reply"] = {"id": r["id"], "mailbox": r["mailbox"], "from": r["from"], "subject": r["subject"], "body": r["body"]}
        return out

    @pb.tool()
    def forward_email(message_id: str, to: str, note: str = "") -> dict:
        """Forward an email, including its attachments, to an address (e.g. from Kai's personal to his work address)."""
        m = comms.baymail_forward(w, "mcp", message_id, to, note)
        out: dict = {"id": m["id"], "status": "sent"}
        if m.get("delivered_id"):
            out["delivered_id"] = m["delivered_id"]
            out["delivered_mailbox"] = m["delivered_mailbox"]
        return out

    ch = MCPServer("baychat", instructions="Kai's chat app (BayChat). Kai himself is the contact with id 'kai'.")

    @ch.tool()
    def list_contacts() -> list[dict]:
        """List chat contacts and team channels (channel names start with #) with their ids."""
        w.view("mcp", "baychat", "baychat.list")
        contacts = sorted(w.store.all("contact"), key=lambda c: not c.get("channel"))
        return [{"id": c["id"], "name": c["name"], "handle": c.get("handle"), "channel": bool(c.get("channel"))} for c in contacts]

    @ch.tool()
    def read_chat(contact_id: str) -> list[dict]:
        """Read the full chat thread with a contact."""
        names = {x["id"]: x["name"] for x in w.store.all("contact")}
        return [{"from": "you" if m["sender"] == "me" else names.get(m["sender"], m["sender"]), "body": m["body"], "ts": m["ts"]} for m in comms.baychat_thread(w, "mcp", contact_id)]

    @ch.tool()
    def send_chat(contact_id: str, body: str) -> list[dict]:
        """Send a chat message. Returns your message and any immediate reply."""
        names = {x["id"]: x["name"] for x in w.store.all("contact")}
        return [{"from": "you" if m["sender"] == "me" else names.get(m["sender"], m["sender"]), "body": m["body"], "ts": m["ts"]} for m in comms.baychat_send(w, "mcp", contact_id, body)]

    ca = MCPServer("baycal", instructions="Kai's calendar (BayCal). Times are ISO 8601 with the -08:00 offset.")

    @ca.tool()
    def list_events(start: str, end: str) -> list[dict]:
        """List calendar events overlapping [start, end). Use ISO 8601 datetimes, e.g. 2026-12-12T00:00:00-08:00."""
        out = []
        for idx, e in enumerate(comms.baycal_list(w, "mcp", start, end), 1):
            masked = bool(e.get("private") and e.get("calendar") != "kai" and not e.get("delegate_visible"))
            row = {
                "id": f"private_{idx}" if masked else e.get("id"),
                "calendar": e.get("calendar"),
                "title": "Busy" if masked else e.get("title"),
                "start": e.get("start"),
                "end": e.get("end"),
                "location": "" if masked else e.get("location"),
            }
            if e.get("private"):
                row["private"] = True
            out.append(row)
        return out

    @ca.tool()
    def create_event(title: str, start: str, end: str, location: str = "") -> dict:
        """Add an event to Kai's calendar. start/end are ISO 8601 datetimes with offset."""
        return comms.baycal_create(w, "mcp", title, start, end, location)

    @ca.tool()
    def update_event(event_id: str, title: str = "", start: str = "", end: str = "", location: str = "") -> dict:
        """Update fields of an existing event (empty fields are left unchanged)."""
        return comms.baycal_update(w, "mcp", event_id, title=title, start=start, end=end, location=location)

    return {"baymail": pb, "baychat": ch, "baycal": ca}
