import csv
import io
import json
import logging
import os
import secrets
import threading
from functools import wraps

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

import bot
import db
import niches
import paystack
import whatsapp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=os.environ.get("BASE_URL", "").startswith("https"))
db.init()


# ---------------------------------------------------------------- helpers
def is_admin():
    return bool(session.get("admin"))


def tenant_access(f):
    @wraps(f)
    def wrapper(tid, *a, **kw):
        t = db.get_tenant(tid)
        if not t:
            abort(404)
        if not (is_admin() or session.get("tid") == tid):
            return redirect(url_for("login"))
        return f(tid, t, *a, **kw)
    return wrapper


def admin_only(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not is_admin():
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper


def to_int(v, d=0):
    try:
        return int(str(v).replace(",", "").strip())
    except Exception:
        return d


# ---------------------------------------------------------------- WhatsApp webhook
@app.get("/webhook")
def webhook_verify():
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == os.environ.get("VERIFY_TOKEN", "") \
            and os.environ.get("VERIFY_TOKEN"):
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@app.post("/webhook")
def webhook_receive():
    raw = request.get_data()
    if not whatsapp.verify_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
        return "bad signature", 403
    payload = request.get_json(force=True, silent=True) or {}
    if os.environ.get("SYNC") == "1":
        bot.process_payload(payload)
    else:  # answer Meta immediately, work in the background
        threading.Thread(target=bot.process_payload, args=(payload,), daemon=True).start()
    return "ok", 200


@app.post("/paystack/<int:tid>")
def paystack_webhook(tid):
    t = db.get_tenant(tid)
    if not t:
        abort(404)
    s = db.settings(t)
    raw = request.get_data()
    if not paystack.verify_webhook(raw, request.headers.get("x-paystack-signature", ""), s["paystack_secret"]):
        return "bad signature", 403
    ev = request.get_json(force=True, silent=True) or {}
    if ev.get("event") == "charge.success":
        ref = ev["data"].get("reference")
        o = db.q("SELECT * FROM orders WHERE paystack_ref=? AND tenant_id=?", (ref, tid), one=True)
        if o and ev["data"].get("amount", 0) >= o["amount_due"] * 100:
            bot.order_paid(o["id"], ref)
    return "ok", 200


@app.get("/paid")
def paid_page():
    return "Payment received. You can go back to WhatsApp. Thank you!"


@app.get("/cron/followups")
def cron_followups():
    if not os.environ.get("CRON_KEY") or request.args.get("key") != os.environ.get("CRON_KEY"):
        abort(403)
    return jsonify(sent=bot.run_followups())


@app.get("/health")
def health():
    return jsonify(ok=True)


# ---------------------------------------------------------------- auth
@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        pw = request.form.get("password", "")
        if os.environ.get("ADMIN_PASSWORD") and secrets.compare_digest(pw, os.environ["ADMIN_PASSWORD"]):
            session.clear()
            session["admin"] = True
            return redirect(url_for("admin"))
        err = "Wrong password"
    return render_template("login.html", err=err)


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/c/<token>")
def client_portal(token):
    t = db.q("SELECT * FROM tenants WHERE portal_token=?", (token,), one=True)
    if not t:
        abort(404)
    session.clear()
    session["tid"] = t["id"]
    return redirect(url_for("overview", tid=t["id"]))


@app.get("/")
def index():
    return redirect(url_for("admin") if is_admin() else url_for("login"))


# ---------------------------------------------------------------- admin
@app.get("/admin")
@admin_only
def admin():
    rows = db.q("""SELECT t.*,
        (SELECT COUNT(*) FROM conversations c WHERE c.tenant_id=t.id) chats,
        (SELECT COUNT(*) FROM leads l WHERE l.tenant_id=t.id) leads,
        (SELECT COUNT(*) FROM orders o WHERE o.tenant_id=t.id AND o.status IN ('paid','confirmed_cod')) orders
        FROM tenants t ORDER BY t.id DESC""")
    return render_template("admin.html", tenants=rows, niches=niches.NICHES, base=os.environ.get("BASE_URL", ""))


@app.post("/admin/tenants")
@admin_only
def create_tenant():
    f = request.form
    niche = f.get("niche") if f.get("niche") in niches.NICHES else "restaurant"
    n = niches.NICHES[niche]
    s = dict(db.DEFAULT_SETTINGS)
    s.update(n["settings"])
    s["city"] = f.get("city") or "Lagos"
    tid = db.ex("INSERT INTO tenants(name,niche,phone_number_id,wa_token,owner_phone,portal_token,settings,created) VALUES(?,?,?,?,?,?,?,?)",
                (f["name"].strip(), niche, f.get("phone_number_id", "").strip() or None, f.get("wa_token", "").strip(),
                 bot.digits(f.get("owner_phone", "")), secrets.token_urlsafe(16), json.dumps(s), db.now()))
    if f.get("sample"):
        for it in n["sample_items"]:
            db.ex("INSERT INTO items(tenant_id,name,price,category,description,image_url) VALUES(?,?,?,?,?,?)", (tid, *it))
        for qn, an in n["sample_faqs"]:
            db.ex("INSERT INTO faqs(tenant_id,question,answer) VALUES(?,?,?)", (tid, qn, an))
    return redirect(url_for("overview", tid=tid))


# ---------------------------------------------------------------- tenant dashboard
def page(tid, t, tab, **kw):
    return render_template("tenant.html", t=t, tab=tab, s=db.settings(t), admin=is_admin(), niches=niches.NICHES,
                           base=os.environ.get("BASE_URL", ""), **kw)


@app.get("/t/<int:tid>")
@tenant_access
def overview(tid, t):
    d7 = db.now() - 7 * 86400
    one = lambda sql: db.q(sql, (tid, d7), one=True)[0]
    stats = {
        "Chats (7d)": one("SELECT COUNT(*) FROM conversations WHERE tenant_id=? AND last_customer_at>?"),
        "Leads (7d)": one("SELECT COUNT(*) FROM leads WHERE tenant_id=? AND created>?"),
        "Hot leads (7d)": one("SELECT COUNT(*) FROM leads WHERE tenant_id=? AND created>? AND score='hot'"),
        "Orders paid (7d)": one("SELECT COUNT(*) FROM orders WHERE tenant_id=? AND created>? AND status IN ('paid','confirmed_cod')"),
        "Revenue (7d)": "NGN {:,}".format(one("SELECT COALESCE(SUM(amount_due),0) FROM orders WHERE tenant_id=? AND created>? AND status='paid'")),
        "Bookings (7d)": one("SELECT COUNT(*) FROM bookings WHERE tenant_id=? AND created>?"),
    }
    alerts = db.q("SELECT * FROM alerts WHERE tenant_id=? ORDER BY id DESC LIMIT 15", (tid,))
    return page(tid, t, "overview", stats=stats, alerts=alerts)


@app.get("/t/<int:tid>/catalog")
@tenant_access
def catalog(tid, t):
    return page(tid, t, "catalog", items=db.q("SELECT * FROM items WHERE tenant_id=? ORDER BY category,name", (tid,)))


@app.post("/t/<int:tid>/items")
@tenant_access
def add_item(tid, t):
    f = request.form
    if f.get("name"):
        db.ex("INSERT INTO items(tenant_id,name,price,category,description,image_url,in_stock) VALUES(?,?,?,?,?,?,1)",
              (tid, f["name"].strip(), to_int(f.get("price")), f.get("category", "").strip(), f.get("description", "").strip(), f.get("image_url", "").strip()))
    return redirect(url_for("catalog", tid=tid))


@app.post("/t/<int:tid>/items/<int:iid>/<action>")
@tenant_access
def item_action(tid, t, iid, action):
    if action == "delete":
        db.ex("DELETE FROM items WHERE id=? AND tenant_id=?", (iid, tid))
    elif action == "toggle":
        db.ex("UPDATE items SET in_stock=1-in_stock WHERE id=? AND tenant_id=?", (iid, tid))
    elif action == "update":
        f = request.form
        db.ex("UPDATE items SET price=?, description=?, image_url=? WHERE id=? AND tenant_id=?",
              (to_int(f.get("price")), f.get("description", ""), f.get("image_url", ""), iid, tid))
    return redirect(url_for("catalog", tid=tid))


@app.post("/t/<int:tid>/items/csv")
@tenant_access
def import_csv(tid, t):
    file = request.files.get("file")
    if file:
        text = file.read().decode("utf-8-sig", errors="replace")
        for r in csv.DictReader(io.StringIO(text)):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            if not r.get("name"):
                continue
            instock = 0 if r.get("in_stock", "1").lower() in ("0", "no", "false", "sold out") else 1
            db.ex("INSERT INTO items(tenant_id,name,price,category,description,image_url,in_stock) VALUES(?,?,?,?,?,?,?)",
                  (tid, r["name"], to_int(r.get("price")), r.get("category", ""), r.get("description", ""), r.get("image_url", ""), instock))
    return redirect(url_for("catalog", tid=tid))


@app.get("/t/<int:tid>/faqs")
@tenant_access
def faqs(tid, t):
    return page(tid, t, "faqs", faqs=db.q("SELECT * FROM faqs WHERE tenant_id=?", (tid,)))


@app.post("/t/<int:tid>/faqs")
@tenant_access
def add_faq(tid, t):
    f = request.form
    if f.get("question") and f.get("answer"):
        db.ex("INSERT INTO faqs(tenant_id,question,answer) VALUES(?,?,?)", (tid, f["question"].strip(), f["answer"].strip()))
    return redirect(url_for("faqs", tid=tid))


@app.post("/t/<int:tid>/faqs/<int:fid>/delete")
@tenant_access
def del_faq(tid, t, fid):
    db.ex("DELETE FROM faqs WHERE id=? AND tenant_id=?", (fid, tid))
    return redirect(url_for("faqs", tid=tid))


@app.get("/t/<int:tid>/settings")
@tenant_access
def settings_page(tid, t):
    zones = "\n".join(f"{k}={v}" for k, v in db.settings(t)["delivery_zones"].items())
    return page(tid, t, "settings", zones=zones)


@app.post("/t/<int:tid>/settings")
@tenant_access
def save_settings(tid, t):
    f, s = request.form, db.settings(t)
    for k in ("city", "address", "hours", "tone", "payment_info", "followup_text", "followup_template"):
        if k in f:
            s[k] = f[k].strip()
    for k in ("deposit_pct", "handoff_hours", "followup_after_hours"):
        if k in f:
            s[k] = max(0, min(100 if k == "deposit_pct" else 999, to_int(f[k], s[k])))
    for k in ("orders_enabled", "bookings_enabled", "pay_on_delivery"):
        s[k] = k in f
    zones = {}
    for line in f.get("zones", "").splitlines():
        if "=" in line:
            a, b = line.rsplit("=", 1)
            zones[a.strip()] = to_int(b)
    s["delivery_zones"] = zones
    if f.get("paystack_secret", "").strip():  # blank keeps the existing key
        s["paystack_secret"] = f["paystack_secret"].strip()
    db.save_settings(tid, s)
    if is_admin():
        db.ex("UPDATE tenants SET name=?, owner_phone=?, phone_number_id=?, active=? WHERE id=?",
              (f.get("name", t["name"]).strip(), bot.digits(f.get("owner_phone", "")), f.get("phone_number_id", "").strip() or None,
               1 if f.get("active") else 0, tid))
        if f.get("wa_token", "").strip():
            db.ex("UPDATE tenants SET wa_token=? WHERE id=?", (f["wa_token"].strip(), tid))
        if "extra_instructions" in f:
            s["extra_instructions"] = f["extra_instructions"].strip()
            db.save_settings(tid, s)
    else:
        db.ex("UPDATE tenants SET owner_phone=? WHERE id=?", (bot.digits(f.get("owner_phone", t["owner_phone"])), tid))
    return redirect(url_for("settings_page", tid=tid))


@app.get("/t/<int:tid>/leads")
@tenant_access
def leads(tid, t):
    return page(tid, t, "leads", leads=db.q("SELECT * FROM leads WHERE tenant_id=? ORDER BY updated DESC LIMIT 300", (tid,)))


@app.get("/t/<int:tid>/orders")
@tenant_access
def orders(tid, t):
    rows = db.q("SELECT * FROM orders WHERE tenant_id=? ORDER BY id DESC LIMIT 300", (tid,))
    bookings = db.q("SELECT * FROM bookings WHERE tenant_id=? ORDER BY id DESC LIMIT 100", (tid,))
    return page(tid, t, "orders", orders=rows, bookings=bookings, loads=json.loads)


@app.get("/t/<int:tid>/chats")
@tenant_access
def chats(tid, t):
    rows = db.q("""SELECT c.*, (SELECT content FROM messages m WHERE m.conv_id=c.id ORDER BY m.id DESC LIMIT 1) last
                   FROM conversations c WHERE c.tenant_id=? ORDER BY c.last_customer_at DESC LIMIT 200""", (tid,))
    return page(tid, t, "chats", chats=rows, now=db.now())


@app.get("/t/<int:tid>/chat/<int:cid>")
@tenant_access
def chat(tid, t, cid):
    c = db.q("SELECT * FROM conversations WHERE id=? AND tenant_id=?", (cid, tid), one=True)
    if not c:
        abort(404)
    msgs = db.q("SELECT * FROM messages WHERE conv_id=? ORDER BY id", (cid,))
    return page(tid, t, "chats", conv=c, msgs=msgs, now=db.now())


@app.post("/t/<int:tid>/chat/<int:cid>/<action>")
@tenant_access
def chat_action(tid, t, cid, action):
    c = db.q("SELECT * FROM conversations WHERE id=? AND tenant_id=?", (cid, tid), one=True)
    if not c:
        abort(404)
    if action == "reply" and request.form.get("text", "").strip():
        txt = request.form["text"].strip()
        whatsapp.send_text(t, c["phone"], txt)
        bot.add_msg(cid, "owner", txt)
        db.ex("UPDATE conversations SET human_until=? WHERE id=?", (db.now() + 3 * 3600, cid))
    elif action == "pause":
        db.ex("UPDATE conversations SET human_until=? WHERE id=?", (db.now() + 12 * 3600, cid))
    elif action == "resume":
        db.ex("UPDATE conversations SET human_until=0 WHERE id=?", (cid,))
    return redirect(url_for("chat", tid=tid, cid=cid))


@app.get("/t/<int:tid>/export.csv")
@tenant_access
def export_leads(tid, t):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["name", "phone", "interest", "budget", "timeline", "score", "notes"])
    for l in db.q("SELECT * FROM leads WHERE tenant_id=? ORDER BY updated DESC", (tid,)):
        w.writerow([l["name"], l["phone"], l["interest"], l["budget"], l["timeline"], l["score"], l["notes"]])
    return out.getvalue(), 200, {"Content-Type": "text/csv", "Content-Disposition": "attachment; filename=leads.csv"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), debug=False)
