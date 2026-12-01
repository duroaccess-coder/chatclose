"""WhatsApp Cloud API helpers (Meta). Set WA_DRY_RUN=1 to log instead of sending."""
import hashlib
import hmac
import logging
import os

import requests

log = logging.getLogger("whatsapp")
GRAPH = "https://graph.facebook.com/v21.0"
DRY_OUTBOX = []  # filled in dry-run mode (used by tests)


def verify_signature(raw_body: bytes, header: str) -> bool:
    secret = os.environ.get("META_APP_SECRET", "")
    if not secret:
        log.warning("META_APP_SECRET not set: webhook signatures are NOT being verified")
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


def _post(tenant, payload):
    token = tenant["wa_token"] or os.environ.get("WA_TOKEN", "")
    if os.environ.get("WA_DRY_RUN") == "1" or not token:
        log.info("[dry-run] -> %s", payload)
        DRY_OUTBOX.append(payload)
        return True
    try:
        r = requests.post(
            f"{GRAPH}/{tenant['phone_number_id']}/messages",
            headers={"Authorization": f"Bearer {token}"},
            json=payload, timeout=20)
        if r.status_code >= 300:
            log.error("WhatsApp send failed %s: %s", r.status_code, r.text[:300])
            return False
        return True
    except requests.RequestException as e:
        log.error("WhatsApp send error: %s", e)
        return False


def send_text(tenant, to, body):
    return _post(tenant, {"messaging_product": "whatsapp", "to": to, "type": "text",
                          "text": {"body": body[:4000], "preview_url": True}})


def send_image(tenant, to, url, caption=""):
    return _post(tenant, {"messaging_product": "whatsapp", "to": to, "type": "image",
                          "image": {"link": url, "caption": caption[:900]}})


def send_template(tenant, to, name, params=None, lang="en"):
    comps = []
    if params:
        comps = [{"type": "body", "parameters": [{"type": "text", "text": str(p)} for p in params]}]
    return _post(tenant, {"messaging_product": "whatsapp", "to": to, "type": "template",
                          "template": {"name": name, "language": {"code": lang}, "components": comps}})


def mark_read(tenant, wa_id):
    return _post(tenant, {"messaging_product": "whatsapp", "status": "read", "message_id": wa_id})


def parse_incoming(payload):
    """Return a list of normalized inbound messages from a webhook payload."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            pnid = v.get("metadata", {}).get("phone_number_id")
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in v.get("contacts", [])}
            for m in v.get("messages", []):
                typ = m.get("type")
                text = ""
                if typ == "text":
                    text = m["text"]["body"]
                elif typ == "interactive":
                    i = m["interactive"]
                    text = (i.get("button_reply") or i.get("list_reply") or {}).get("title", "")
                elif typ == "button":
                    text = m.get("button", {}).get("text", "")
                out.append({"phone_number_id": pnid, "from": m.get("from"), "name": names.get(m.get("from"), ""),
                            "wa_id": m.get("id"), "type": typ, "text": text})
    return out
