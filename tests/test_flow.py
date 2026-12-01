import hashlib
import hmac
import json
import os
import sys
import tempfile

os.environ.update({"DB_PATH": os.path.join(tempfile.mkdtemp(), "t.db"), "SYNC": "1", "WA_DRY_RUN": "1",
                   "ADMIN_PASSWORD": "pw123", "META_APP_SECRET": "appsecret", "VERIFY_TOKEN": "vt",
                   "CRON_KEY": "ck", "BASE_URL": "https://x.test", "SECRET_KEY": "k"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import ai  # noqa: E402
import app as appmod  # noqa: E402
import db  # noqa: E402
import paystack  # noqa: E402
import whatsapp  # noqa: E402

PNID = "1000001"
OWNER = "2348000000001"
CUSTOMER = "2348099999999"


@pytest.fixture(scope="module")
def client():
    return appmod.app.test_client()


@pytest.fixture(scope="module")
def tenant(client):
    client.post("/login", data={"password": "pw123"})
    r = client.post("/admin/tenants", data={"name": "Mama Bisi Kitchen", "niche": "restaurant", "phone_number_id": PNID,
                                            "owner_phone": OWNER, "sample": "1", "city": "Lagos"})
    assert r.status_code == 302
    t = db.q("SELECT * FROM tenants WHERE phone_number_id=?", (PNID,), one=True)
    s = db.settings(t)
    s["paystack_secret"] = "sk_test_abc"
    s["delivery_zones"] = {"Lekki Phase 1": 1500}
    db.save_settings(t["id"], s)
    return db.get_tenant(t["id"])


def signed(payload):
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(b"appsecret", raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": sig, "Content-Type": "application/json"}


def inbound(text, wa_id, frm=CUSTOMER, typ="text"):
    return {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": PNID},
            "contacts": [{"wa_id": frm, "profile": {"name": "Ada"}}],
            "messages": [{"from": frm, "id": wa_id, "type": typ, "text": {"body": text}}]}}]}]}


def script(monkeypatch, steps):
    seen = {"systems": []}
    it = iter(steps)

    def fake(system, messages, tools):
        seen["systems"].append(system)
        seen["tools"] = [t["name"] for t in tools]
        return next(it)
    monkeypatch.setattr(ai, "call_claude", fake)
    return seen


def text(t):
    return {"content": [{"type": "text", "text": t}], "stop_reason": "end_turn"}


def tool(name, inp, pre=""):
    blocks = ([{"type": "text", "text": pre}] if pre else []) + [{"type": "tool_use", "id": "tu_" + name, "name": name, "input": inp}]
    return {"content": blocks, "stop_reason": "tool_use"}


def send(client, payload):
    raw, h = signed(payload)
    return client.post("/webhook", data=raw, headers=h)


def test_webhook_verification(client):
    assert client.get("/webhook?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=123").data == b"123"
    assert client.get("/webhook?hub.mode=subscribe&hub.verify_token=bad&hub.challenge=123").status_code == 403


def test_bad_signature_rejected(client, tenant):
    r = client.post("/webhook", data=b"{}", headers={"X-Hub-Signature-256": "sha256=bad"})
    assert r.status_code == 403


def test_order_flow_and_payment(client, tenant, monkeypatch):
    whatsapp.DRY_OUTBOX.clear()
    seen = script(monkeypatch, [
        tool("capture_lead", {"name": "Ada", "interest": "jollof", "score": "warm"}),
        tool("create_order", {"items": [{"name": "Jollof Rice and Chicken", "quantity": 2}],
                              "delivery_address": "12 Admiralty Way", "delivery_zone": "Lekki Phase 1", "customer_name": "Ada"},
             pre="Great choice!"),
        text("Cooking starts once payment is confirmed."),
    ])
    monkeypatch.setattr(paystack, "create_link", lambda *a, **k: ("cc_ref1", "https://paystack.test/pay/abc"))
    assert send(client, inbound("2 jollof and chicken to Lekki Phase 1", "wamid.1")).status_code == 200

    assert "Mama Bisi Kitchen" in seen["systems"][0] and "Jollof Rice and Chicken" in seen["systems"][0]
    assert "create_order" in seen["tools"]
    order = db.q("SELECT * FROM orders", one=True)
    assert order["subtotal"] == 7000 and order["delivery_fee"] == 1500 and order["total"] == 8500  # computed by server
    sent = [m["text"]["body"] for m in whatsapp.DRY_OUTBOX if m.get("type") == "text" and m.get("to") == CUSTOMER]
    assert sent[0] == "Great choice!"
    assert any("https://paystack.test/pay/abc" in s and "8,500" in s for s in sent)

    # Paystack confirms payment -> customer + owner notified
    whatsapp.DRY_OUTBOX.clear()
    ev = {"event": "charge.success", "data": {"reference": "cc_ref1", "amount": 850000}}
    db.ex("UPDATE orders SET paystack_ref='cc_ref1' WHERE id=?", (order["id"],))
    raw = json.dumps(ev).encode()
    sig = hmac.new(b"sk_test_abc", raw, hashlib.sha512).hexdigest()
    assert client.post(f"/paystack/{tenant['id']}", data=raw, headers={"x-paystack-signature": sig}).status_code == 200
    assert db.q("SELECT status FROM orders", one=True)["status"] == "paid"
    to = {m.get("to") for m in whatsapp.DRY_OUTBOX}
    assert CUSTOMER in to and OWNER in to
    # forged webhook rejected, replay does not double-notify
    assert client.post(f"/paystack/{tenant['id']}", data=raw, headers={"x-paystack-signature": "bad"}).status_code == 403
    whatsapp.DRY_OUTBOX.clear()
    client.post(f"/paystack/{tenant['id']}", data=raw, headers={"x-paystack-signature": sig})
    assert whatsapp.DRY_OUTBOX == []


def test_ai_cannot_invent_items_or_zones(client, tenant, monkeypatch):
    before = db.q("SELECT COUNT(*) c FROM orders", one=True)["c"]
    results = {}
    import tools as tl
    orig = tl.run

    def grab(name, inp, ctx):
        out = orig(name, inp, ctx)
        results[name + str(len(results))] = out
        return out
    monkeypatch.setattr(tl, "run", grab)
    script(monkeypatch, [
        tool("create_order", {"items": [{"name": "Gold Plated Suya", "quantity": 1}], "delivery_zone": "Lekki Phase 1"}),
        tool("create_order", {"items": [{"name": "Chapman", "quantity": 1}], "delivery_zone": "Mars"}),
        text("Sorry, let me check."),
    ])
    send(client, inbound("one gold suya", "wamid.2"))
    outs = list(results.values())
    assert outs[0].startswith("ERROR: item not found") and outs[1].startswith("ERROR: unknown delivery zone")
    assert db.q("SELECT COUNT(*) c FROM orders", one=True)["c"] == before


def test_hot_lead_alerts_owner_and_handoff_pauses_bot(client, tenant, monkeypatch):
    whatsapp.DRY_OUTBOX.clear()
    script(monkeypatch, [
        tool("capture_lead", {"name": "Tunde", "interest": "catering for 80", "score": "hot"}),
        tool("handoff_to_human", {"reason": "large catering order"}),
        text("Our team will reply shortly."),
    ])
    send(client, inbound("I need catering for 80 people Saturday", "wamid.3", frm="2348077777777"))
    owner_msgs = [m["text"]["body"] for m in whatsapp.DRY_OUTBOX if m.get("to") == OWNER]
    assert any("HOT LEAD" in m for m in owner_msgs) and any("NEEDS YOU" in m for m in owner_msgs)
    # bot is paused: second message gets no AI call
    called = []
    monkeypatch.setattr(ai, "call_claude", lambda *a, **k: called.append(1) or text("x"))
    whatsapp.DRY_OUTBOX.clear()
    send(client, inbound("hello??", "wamid.4", frm="2348077777777"))
    assert not called and not [m for m in whatsapp.DRY_OUTBOX if m.get("to") == "2348077777777" and m.get("type") == "text"]


def test_duplicate_webhook_ignored(client, tenant, monkeypatch):
    calls = []
    monkeypatch.setattr(ai, "call_claude", lambda *a, **k: calls.append(1) or text("hi"))
    p = inbound("hi", "wamid.dup", frm="2348066666666")
    send(client, p)
    send(client, p)
    assert len(calls) == 1


def test_owner_commands(client, tenant, monkeypatch):
    whatsapp.DRY_OUTBOX.clear()
    send(client, inbound("STATS", "wamid.o1", frm=OWNER))
    assert any("Last 24h" in m["text"]["body"] for m in whatsapp.DRY_OUTBOX if m.get("to") == OWNER)
    send(client, inbound("RESUME 2348077777777", "wamid.o2", frm=OWNER))
    assert db.q("SELECT human_until FROM conversations WHERE phone='2348077777777'", one=True)["human_until"] == 0


def test_followup_sent_once(client, tenant, monkeypatch):
    c = db.q("SELECT * FROM conversations WHERE phone=?", (CUSTOMER,), one=True)
    db.ex("UPDATE orders SET status='cancelled' WHERE conv_id=?", (c["id"],))
    db.ex("UPDATE conversations SET last_customer_at=?, last_followup_at=0 WHERE id=?", (db.now() - 4 * 3600, c["id"]))
    whatsapp.DRY_OUTBOX.clear()
    assert client.get("/cron/followups?key=bad").status_code == 403
    assert client.get("/cron/followups?key=ck").json["sent"] >= 1
    assert client.get("/cron/followups?key=ck").json["sent"] == 0


def test_dashboard_and_client_portal(client, tenant):
    tid = tenant["id"]
    assert client.get(f"/t/{tid}").status_code == 200
    client.post(f"/t/{tid}/items", data={"name": "Zobo", "price": "1,000", "category": "Drinks"})
    assert db.q("SELECT price FROM items WHERE name='Zobo'", one=True)["price"] == 1000
    for tab in ("chats", "leads", "orders", "catalog", "faqs", "settings"):
        assert client.get(f"/t/{tid}/{tab}").status_code == 200, tab
    assert client.get(f"/t/{tid}/export.csv").status_code == 200
    # a client sees only their own tenant; anonymous users are redirected to login
    portal = db.get_tenant(tid)["portal_token"]
    other = appmod.app.test_client()
    assert other.get(f"/t/{tid}").status_code == 302
    assert other.get(f"/c/{portal}").status_code == 302
    assert other.get(f"/t/{tid}/settings").status_code == 200
    assert other.get("/admin").status_code == 302
    assert other.get(f"/t/{tid + 99}").status_code in (302, 404)


def test_3001_autos_seed_and_prompt():
    import seed_3001autos
    seed_3001autos.main()
    seed_3001autos.main()  # idempotent
    t = db.q("SELECT * FROM tenants WHERE name='3001 Autos'", one=True)
    s = db.settings(t)
    assert s["city"] == "Abuja" and not s["orders_enabled"]
    system = ai.build_system(t, s, [], db.q("SELECT * FROM faqs WHERE tenant_id=?", (t["id"],)),
                             {"name": ""}, None, None)
    assert "armoring" in system.lower() and "Do NOT quote" in system and "Central Business District" in system
    import tools
    names = [x["name"] for x in tools.tool_defs(s)]
    assert "book_appointment" in names and "create_order" not in names
