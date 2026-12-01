"""Paystack: each client uses THEIR OWN secret key, so customer money goes straight to the client."""
import hashlib
import hmac
import logging
import secrets

import requests

log = logging.getLogger("paystack")


def create_link(secret_key, amount_naira, phone, order_id, callback_url=None):
    """Return (reference, authorization_url) or (None, None)."""
    ref = f"cc_{order_id}_{secrets.token_hex(4)}"
    body = {"email": f"{phone}@customer.chatclose.app", "amount": int(amount_naira) * 100,
            "reference": ref, "currency": "NGN", "metadata": {"order_id": order_id}}
    if callback_url:
        body["callback_url"] = callback_url
    try:
        r = requests.post("https://api.paystack.co/transaction/initialize",
                          headers={"Authorization": f"Bearer {secret_key}"}, json=body, timeout=20)
        data = r.json()
        if r.status_code == 200 and data.get("status"):
            return ref, data["data"]["authorization_url"]
        log.error("Paystack init failed: %s", r.text[:300])
    except Exception as e:
        log.error("Paystack error: %s", e)
    return None, None


def verify_webhook(raw_body: bytes, signature: str, secret_key: str) -> bool:
    if not secret_key or not signature:
        return False
    expected = hmac.new(secret_key.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature)
