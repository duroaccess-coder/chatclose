"""Actions the AI can take. The AI only ASKS; this code decides. Prices always come from the database."""
import json
import math
import os

import db
import paystack
import whatsapp
from ai import money

SCORES = ["hot", "warm", "cold"]


def tool_defs(s):
    tools = [
        {"name": "capture_lead",
         "description": "Save or update the customer's details. Call as soon as you know their name or need, and again when you learn more.",
         "input_schema": {"type": "object", "properties": {
             "name": {"type": "string"}, "interest": {"type": "string", "description": "What they want, e.g. '3-bed in Lekki' or 'Camry 2018'"},
             "budget": {"type": "string"}, "timeline": {"type": "string"},
             "score": {"type": "string", "enum": SCORES, "description": "hot = ready to buy/visit soon"},
             "notes": {"type": "string"}}, "required": ["score"]}},
        {"name": "show_photos",
         "description": "Send photos of catalog items to the customer (max 4).",
         "input_schema": {"type": "object", "properties": {
             "item_names": {"type": "array", "items": {"type": "string"}}}, "required": ["item_names"]}},
        {"name": "handoff_to_human",
         "description": "Pause the bot and alert the owner. Use for negotiation, complaints, unknown answers, big or custom requests, or when the customer wants a person.",
         "input_schema": {"type": "object", "properties": {
             "reason": {"type": "string"}}, "required": ["reason"]}},
    ]
    if s.get("bookings_enabled"):
        tools.append({"name": "book_appointment",
                      "description": "Record a viewing, inspection, test drive or fitting request and alert the owner.",
                      "input_schema": {"type": "object", "properties": {
                          "customer_name": {"type": "string"},
                          "when": {"type": "string", "description": "Date and time as the customer said it, converted to an exact date if possible"},
                          "purpose": {"type": "string"}}, "required": ["when", "purpose"]}})
    if s.get("orders_enabled"):
        tools.append({"name": "create_order",
                      "description": "Create the order AFTER the customer confirmed items and (if needed) delivery details. The system calculates the total and sends the payment link.",
                      "input_schema": {"type": "object", "properties": {
                          "items": {"type": "array", "items": {"type": "object", "properties": {
                              "name": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["name", "quantity"]}},
                          "customer_name": {"type": "string"},
                          "delivery_address": {"type": "string"},
                          "delivery_zone": {"type": "string"}}, "required": ["items"]}})
    return tools


class Ctx:
    def __init__(self, tenant, s, conv):
        self.tenant, self.s, self.conv = tenant, s, conv
        self.actions = []  # ordered list of ("text", str) / ("image", url, caption)


def _base():
    return os.environ.get("BASE_URL", "").rstrip("/")


def alert_owner(tenant, conv_id, kind, text):
    link = f"{_base()}/t/{tenant['id']}/chat/{conv_id}" if conv_id else ""
    full = f"{text}\n{link}".strip()
    ok = 0
    if tenant["owner_phone"]:
        ok = 1 if whatsapp.send_text(tenant, tenant["owner_phone"], full) else 0
    db.ex("INSERT INTO alerts(tenant_id,conv_id,kind,text,sent_ok,created) VALUES(?,?,?,?,?,?)",
          (tenant["id"], conv_id, kind, text, ok, db.now()))


def _find(items, name):
    n = (name or "").strip().lower()
    for it in items:
        if it["name"].lower() == n:
            return it
    for it in items:
        if n and (n in it["name"].lower() or it["name"].lower() in n):
            return it
    return None


def run(name, inp, ctx):
    try:
        fn = {"capture_lead": _capture_lead, "show_photos": _show_photos, "handoff_to_human": _handoff,
              "book_appointment": _book, "create_order": _create_order}.get(name)
        if not fn:
            return "ERROR: unknown tool"
        return fn(inp or {}, ctx)
    except Exception as e:  # never crash the conversation
        return f"ERROR: {e}"


def _capture_lead(inp, ctx):
    t, c = ctx.tenant, ctx.conv
    score = inp.get("score") if inp.get("score") in SCORES else "warm"
    name = (inp.get("name") or "").strip()
    if name and name != c["name"]:
        db.ex("UPDATE conversations SET name=? WHERE id=?", (name, c["id"]))
    row = db.q("SELECT * FROM leads WHERE conv_id=?", (c["id"],), one=True)
    vals = {k: (inp.get(k) or (row[k] if row else "")) for k in ("interest", "budget", "timeline", "notes")}
    vals["name"] = name or (row["name"] if row else "") or c["name"]
    if row:
        db.ex("UPDATE leads SET name=?,interest=?,budget=?,timeline=?,notes=?,score=?,updated=? WHERE id=?",
              (vals["name"], vals["interest"], vals["budget"], vals["timeline"], vals["notes"], score, db.now(), row["id"]))
    else:
        db.ex("INSERT INTO leads(tenant_id,conv_id,name,phone,interest,budget,timeline,score,notes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (t["id"], c["id"], vals["name"], c["phone"], vals["interest"], vals["budget"], vals["timeline"], score, vals["notes"], db.now(), db.now()))
    row = db.q("SELECT * FROM leads WHERE conv_id=?", (c["id"],), one=True)
    if score == "hot" and not row["alerted"]:
        db.ex("UPDATE leads SET alerted=1 WHERE id=?", (row["id"],))
        alert_owner(t, c["id"], "hot_lead",
                    f"HOT LEAD: {vals['name'] or c['phone']} ({c['phone']})\nWants: {vals['interest']}\nBudget: {vals['budget']}\nTimeline: {vals['timeline']}")
    return "Lead saved."


def _show_photos(inp, ctx):
    items = db.q("SELECT * FROM items WHERE tenant_id=?", (ctx.tenant["id"],))
    sent, missing = [], []
    for n in (inp.get("item_names") or [])[:4]:
        it = _find(items, n)
        if it and it["image_url"]:
            ctx.actions.append(("image", it["image_url"], f"{it['name']} - {money(it['price'])}"))
            sent.append(it["name"])
        else:
            missing.append(n)
    return f"Sent photos: {sent}. No photo available for: {missing}." if missing else f"Sent photos: {sent}."


def _handoff(inp, ctx):
    t, c, s = ctx.tenant, ctx.conv, ctx.s
    db.ex("UPDATE conversations SET human_until=? WHERE id=?", (db.now() + s["handoff_hours"] * 3600, c["id"]))
    alert_owner(t, c["id"], "handoff", f"NEEDS YOU: {c['name'] or c['phone']} ({c['phone']})\nReason: {inp.get('reason', '')}")
    return "Owner notified and the bot is paused for this customer. Tell the customer a team member will reply shortly."


def _book(inp, ctx):
    t, c = ctx.tenant, ctx.conv
    name = inp.get("customer_name") or c["name"]
    db.ex("INSERT INTO bookings(tenant_id,conv_id,customer_name,when_text,purpose,created) VALUES(?,?,?,?,?,?)",
          (t["id"], c["id"], name, inp.get("when", ""), inp.get("purpose", ""), db.now()))
    alert_owner(t, c["id"], "booking", f"NEW BOOKING: {name or c['phone']} ({c['phone']})\nWhen: {inp.get('when')}\nFor: {inp.get('purpose')}")
    return "Booking recorded and owner notified. Confirm the time to the customer."


def _create_order(inp, ctx):
    t, c, s = ctx.tenant, ctx.conv, ctx.s
    items = db.q("SELECT * FROM items WHERE tenant_id=?", (t["id"],))
    lines, subtotal = [], 0
    for row in inp.get("items") or []:
        it = _find(items, row.get("name"))
        if not it:
            return f"ERROR: item not found in catalog: {row.get('name')}. Ask the customer to choose from the catalog."
        if not it["in_stock"]:
            return f"ERROR: {it['name']} is sold out. Suggest an alternative."
        qty = max(1, int(row.get("quantity") or 1))
        lines.append({"name": it["name"], "qty": qty, "price": it["price"]})
        subtotal += it["price"] * qty
    if not lines:
        return "ERROR: no items."
    fee, zone = 0, (inp.get("delivery_zone") or "").strip()
    if s["delivery_zones"]:
        match = next((k for k in s["delivery_zones"] if k.lower() == zone.lower()), None)
        if not match:
            return "ERROR: unknown delivery zone. Available zones: " + ", ".join(s["delivery_zones"]) + ". Ask the customer."
        zone, fee = match, int(s["delivery_zones"][match])
    total = subtotal + fee
    due = math.ceil(total * int(s["deposit_pct"]) / 100)
    name = inp.get("customer_name") or c["name"]
    if name and name != c["name"]:
        db.ex("UPDATE conversations SET name=? WHERE id=?", (name, c["id"]))
    oid = db.ex("INSERT INTO orders(tenant_id,conv_id,items_json,subtotal,delivery_fee,total,amount_due,address,zone,customer_name,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (t["id"], c["id"], json.dumps(lines), subtotal, fee, total, due, inp.get("delivery_address", ""), zone, name, db.now()))
    summary = "\n".join(f"{l['qty']} x {l['name']} = {money(l['price'] * l['qty'])}" for l in lines)
    if fee:
        summary += f"\nDelivery ({zone}): {money(fee)}"
    summary += f"\nTotal: {money(total)}"
    if due != total:
        summary += f"\nDeposit due now ({s['deposit_pct']}%): {money(due)}"

    if s["paystack_secret"]:
        ref, url = paystack.create_link(s["paystack_secret"], due, c["phone"], oid, _base() + "/paid" if _base() else None)
        if url:
            db.ex("UPDATE orders SET paystack_ref=?, pay_url=? WHERE id=?", (ref, url, oid))
            ctx.actions.append(("text", f"Order #{oid}\n{summary}\n\nPay securely here: {url}"))
            return f"Order #{oid} created, total {money(total)}. Payment link sent automatically. Do not repeat the link."
    if s["pay_on_delivery"]:
        db.ex("UPDATE orders SET status='confirmed_cod' WHERE id=?", (oid,))
        ctx.actions.append(("text", f"Order #{oid} confirmed (pay on delivery)\n{summary}"))
        alert_owner(t, c["id"], "order", f"NEW ORDER #{oid} (pay on delivery): {name or c['phone']}\n{summary}\nAddress: {inp.get('delivery_address', '')}")
        return f"Order #{oid} confirmed as pay on delivery."
    if s["payment_info"]:
        ctx.actions.append(("text", f"Order #{oid}\n{summary}\n\nPay by transfer to:\n{s['payment_info']}\nSend your payment receipt here after paying."))
        alert_owner(t, c["id"], "order", f"NEW ORDER #{oid} awaiting transfer: {name or c['phone']}\n{summary}")
        return f"Order #{oid} created. Bank details sent automatically."
    _handoff({"reason": f"Order #{oid} created but no payment method is configured"}, ctx)
    return f"Order #{oid} created but payment could not be set up. Owner notified. Tell the customer the team will send payment details shortly."
