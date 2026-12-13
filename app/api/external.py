"""System-admin issued credentials for the external, read-only report API."""
import hashlib
import hmac
import re
import secrets
import time

from ..checks import bad
from ..panel import app, share_url, store
from ..web import Page

_CREDENTIAL = re.compile(r"(?i:Bearer) ([a-f0-9]{24})\.([A-Za-z0-9_-]{43})", re.ASCII)


@app.get("/api/external/tokens")
def tokens(req):
    rows = store.peek(lambda st: [
        {"id": key, "name": item["name"], "created": item["created"]}
        for key, item in st.get("external_tokens", {}).items()
    ])
    return {"url": share_url("data/value.csv"), "tokens": rows}


@app.post("/api/external/tokens")
def create_token(req):
    name = req.json(limit=2048).get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or re.search(r"[\x00-\x1f\x7f]", name):
        bad("err.bad_value", field="name")
    secret = secrets.token_urlsafe(32)
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()

    def save(st):
        records = st.setdefault("external_tokens", {})
        while (key := secrets.token_hex(12)) in records:
            pass
        records[key] = {"name": name.strip(), "created": int(time.time()), "digest": digest}
        return key

    key = store.mutate(save)
    return {"token": f"{key}.{secret}"}


@app.delete("/api/external/tokens/{key}")
def revoke_token(req, key):
    if not re.fullmatch(r"[a-f0-9]{24}", key):
        bad("err.not_found", 404)
    store.mutate(lambda st: st.get("external_tokens", {}).pop(key, None))
    return {"ok": True}


@app.get(r"/s/data/value\.csv", public=True)
def report_csv(req):
    header = req.headers.get("Authorization", "")
    if not (match := _CREDENTIAL.fullmatch(header)):
        bad("err.not_found", 404)
    key, secret = match.groups()
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()

    def count(st):
        saved = st.get("external_tokens", {}).get(key)
        if not saved or not hmac.compare_digest(saved["digest"], digest):
            return None
        return sum(a["enabled"] is True for a in st.get("panel_accounts", {}).values())

    number = store.peek(count)
    if number is None:
        bad("err.not_found", 404)
    return Page(f"{number}\r\n".encode("ascii"), "text/csv; charset=utf-8")
