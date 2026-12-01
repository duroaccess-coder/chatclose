"""Message pipeline: inbound WhatsApp message -> AI turn (with tools) -> outbound WhatsApp messages."""
import json
import logging
import re

import ai
import db
import tools
import whatsapp

log = logging.getLogger("bot")
MAX_USER_MSGS_PER_HOUR = 40


def digits(p):
    return re.sub(r"\D", "", p or "")


def get_conv(tenant, phone, name=""):
    row = db.q("SELECT * FROM conversations WHERE tenant_id=? AND phone=?", (tenant["id"], phone), one=True)
    if row:
        if name and not row["name"]:
            db.ex("UPDATE conversations SET name=? WHERE id=?", (name, row["id"]))
            row = db.q("SELECT * FROM conversations WHERE id=?", (row["id"],), one=True)
        return row
    cid = db.ex("INSERT INTO conversations(tenant_id,phone,name,created) VALUES(?,?,?,?)", (tenant["id"], phone, name, db.now()))
    return db.q("SELECT * FROM conversations WHERE id=?", (cid,), one=True)


def add_msg(conv_id, role, content):
    db.ex("INSERT INTO messages(conv_id,role,content,created) VALUES(?,?,?,?)", (conv_id, role, content, db.now()))


def history(conv_id, limit=16):
    rows = db.q("SELECT role, content FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT ?", (conv_id, limit))[::-1]
    out = []
    for r in rows:
        role = "user" if r["role"] == "user" else "assistant"  # owner messages count as assistant context
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + r["content"]
        else:
            out.append({"role": role, "content": r["content"]})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def send_actions(tenant, conv, actions):
    for a in actions:
        if a[0] == "text":
            whatsapp.send_text(tenant, conv["phone"], a[1])
            add_msg(conv["id"], "assistant", a[1])
        elif a[0] == "image":
            whatsapp.send_image(tenant, conv["phone"], a[1], a[2])
            add_msg(conv["id"], "assistant", f"[photo] {a[2]}")


def ai_reply(tenant, conv):
    s = db.settings(tenant)
    items = db.q("SELECT * FROM items WHERE tenant_id=? ORDER BY category, name", (tenant["id"],))
    faqs = db.q("SELECT * FROM faqs WHERE tenant_id=?", (tenant["id"],))
    lead = db.q("SELECT * FROM leads WHERE conv_id=?", (conv["id"],), one=True)
    order = db.q("SELECT * FROM orders WHERE conv_id=? AND status IN ('awaiting_payment','paid','confirmed_cod') ORDER BY id DESC LIMIT 1",
                 (conv["id"],), one=True)
    system = ai.build_system(tenant, s, items, faqs, conv, lead, order)
    tool_list = tools.tool_defs(s)
    ctx = tools.Ctx(tenant, s, conv)
    msgs = history(conv["id"])
    for _ in range(5):
        resp = ai.call_claude(system, msgs, tool_list)
        blocks = resp.get("content", [])
        uses = []
        for b in blocks:
            if b["type"] == "text" and b["text"].strip():
                ctx.actions.append(("text", b["text"].strip()))
            elif b["type"] == "tool_use":
                uses.append(b)
        if not uses or resp.get("stop_reason") != "tool_use":
            break
        msgs.append({"role": "assistant", "content": blocks})
        results = [{"type": "tool_result", "tool_use_id": u["id"], "content": tools.run(u["name"], u["input"], ctx)} for u in uses]
        msgs.append({"role": "user", "content": results})
    return ctx.actions


def handle_message(m):
    """m: normalized inbound message from whatsapp.parse_incoming."""
    if not m.get("wa_id") or not m.get("from"):
        return
    if db.q("SELECT 1 FROM processed WHERE wa_id=?", (m["wa_id"],), one=True):
        return  # Meta retries webhooks; ignore duplicates
    db.ex("INSERT INTO processed(wa_id,created) VALUES(?,?)", (m["wa_id"], db.now()))
    tenant = db.q("SELECT * FROM tenants WHERE phone_number_id=? AND active=1", (m["phone_number_id"],), one=True)
    if not tenant:
        log.warning("No tenant for phone_number_id %s", m["phone_number_id"])
        return
    sender = digits(m["from"])
    if tenant["owner_phone"] and sender == digits(tenant["owner_phone"]):
        return owner_command(tenant, m["text"])
    conv = get_conv(tenant, sender, m.get("name", ""))
    db.ex("UPDATE conversations SET last_customer_at=?, last_followup_at=0 WHERE id=?", (db.now(), conv["id"]))
    whatsapp.mark_read(tenant, m["wa_id"])

    if m["type"] in ("text", "interactive", "button") and m["text"]:
        text = m["text"][:1500]
    elif m["type"] == "image":
        text = "[customer sent an image]"
    elif m["type"] in ("audio", "voice"):
        text = "[customer sent a voice note]"
    else:
        text = f"[customer sent a {m['type']}]"
    add_msg(conv["id"], "user", text)

    recent = db.q("SELECT COUNT(*) c FROM messages WHERE conv_id=? AND role='user' AND created>?", (conv["id"], db.now() - 3600), one=True)["c"]
    if recent > MAX_USER_MSGS_PER_HOUR:
        return
    if conv["human_until"] > db.now():
        return  # a human owns this chat; the owner sees it in the dashboard

    if m["type"] in ("audio", "voice"):
        send_actions(tenant, conv, [("text", "Thanks! I can't listen to voice notes yet. Please type your message and I will help right away.")])
        return
    if m["type"] == "image":
        send_actions(tenant, conv, [("text", "Thanks, received! The team will check it. Is there anything else I can help with?")])
        tools.alert_owner(tenant, conv["id"], "media", f"{conv['name'] or conv['phone']} sent an image (maybe a payment receipt).")
        return
    try:
        actions = ai_reply(tenant, conv)
        send_actions(tenant, conv, actions)
    except Exception as e:
        log.exception("AI turn failed: %s", e)
        send_actions(tenant, conv, [("text", "Sorry, I'm having a small issue. A team member will reply shortly.")])
        tools.alert_owner(tenant, conv["id"], "error", f"Bot error with {conv['phone']}: {e}")


def process_payload(payload):
    for m in whatsapp.parse_incoming(payload):
        try:
            handle_message(m)
        except Exception:
            log.exception("handle_message failed")


def owner_command(tenant, text):
    """Owner can text the business number: STATS | PAUSE <phone> | RESUME <phone> | REPLY <phone> <message>"""
    parts = (text or "").strip().split(None, 2)
    cmd = parts[0].upper() if parts else ""
    to_owner = lambda msg: whatsapp.send_text(tenant, tenant["owner_phone"], msg)
    if cmd == "STATS":
        d = db.now() - 86400
        n = lambda sql: db.q(sql, (tenant["id"], d), one=True)[0]
        to_owner("Last 24h: %d chats, %d leads, %d orders, %d bookings" % (
            n("SELECT COUNT(DISTINCT conv_id) FROM messages m JOIN conversations c ON c.id=m.conv_id WHERE c.tenant_id=? AND m.created>?"),
            n("SELECT COUNT(*) FROM leads WHERE tenant_id=? AND created>?"),
            n("SELECT COUNT(*) FROM orders WHERE tenant_id=? AND created>?"),
            n("SELECT COUNT(*) FROM bookings WHERE tenant_id=? AND created>?")))
    elif cmd in ("PAUSE", "RESUME", "REPLY") and len(parts) >= 2:
        conv = db.q("SELECT * FROM conversations WHERE tenant_id=? AND phone=?", (tenant["id"], digits(parts[1])), one=True)
        if not conv:
            return to_owner("No chat found for that number.")
        if cmd == "PAUSE":
            db.ex("UPDATE conversations SET human_until=? WHERE id=?", (db.now() + 12 * 3600, conv["id"]))
            to_owner("Bot paused for 12h on " + conv["phone"])
        elif cmd == "RESUME":
            db.ex("UPDATE conversations SET human_until=0 WHERE id=?", (conv["id"],))
            to_owner("Bot resumed on " + conv["phone"])
        elif len(parts) == 3:
            whatsapp.send_text(tenant, conv["phone"], parts[2])
            add_msg(conv["id"], "owner", parts[2])
            db.ex("UPDATE conversations SET human_until=? WHERE id=?", (db.now() + 3 * 3600, conv["id"]))
    else:
        to_owner("Commands: STATS | PAUSE <phone> | RESUME <phone> | REPLY <phone> <message>")


def order_paid(order_id, ref=None):
    o = db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True)
    if not o or o["status"] == "paid":
        return False
    db.ex("UPDATE orders SET status='paid' WHERE id=?", (order_id,))
    tenant = db.get_tenant(o["tenant_id"])
    conv = db.q("SELECT * FROM conversations WHERE id=?", (o["conv_id"],), one=True)
    lines = "\n".join(f"{l['qty']} x {l['name']}" for l in json.loads(o["items_json"]))
    send_actions(tenant, conv, [("text", f"Payment received. Thank you! Order #{o['id']} is confirmed.\n{lines}")])
    tools.alert_owner(tenant, conv["id"], "paid",
                      f"PAID #{o['id']}: {ai.money(o['amount_due'])} from {o['customer_name'] or conv['phone']}\n{lines}\nAddress: {o['address']}")
    return True


def run_followups():
    """Call every ~30 min. Nudges warm/hot leads who went quiet, once, inside WhatsApp's 24h window (or via template after)."""
    sent = 0
    now = db.now()
    rows = db.q("""SELECT c.*, l.interest, l.score FROM conversations c JOIN leads l ON l.conv_id=c.id
                   WHERE l.score IN ('hot','warm') AND c.last_followup_at=0 AND c.last_customer_at>0 AND c.human_until<?""", (now,))
    for c in rows:
        tenant = db.get_tenant(c["tenant_id"])
        s = db.settings(tenant)
        quiet = now - c["last_customer_at"]
        if quiet < s["followup_after_hours"] * 3600 or quiet > 72 * 3600:
            continue
        paid = db.q("SELECT 1 FROM orders WHERE conv_id=? AND status IN ('paid','confirmed_cod')", (c["id"],), one=True)
        if paid:
            continue
        name = c["name"] or "there"
        if quiet < 23 * 3600:
            ok = whatsapp.send_text(tenant, c["phone"], s["followup_text"].format(name=name, interest=c["interest"] or "your request"))
        elif s["followup_template"]:
            ok = whatsapp.send_template(tenant, c["phone"], s["followup_template"], [name])
        else:
            continue
        if ok:
            add_msg(c["id"], "assistant", "[follow-up sent]")
            db.ex("UPDATE conversations SET last_followup_at=? WHERE id=?", (now, c["id"]))
            sent += 1
    return sent
