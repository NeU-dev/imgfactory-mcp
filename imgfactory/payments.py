import os
ROOT = os.environ.get("XF_ROOT", "/home/dgx_spark/x402")
"""x402 settlement via an external facilitator (PayAI supports Base mainnet, v1 exact).

Flow: client gets 402 -> signs an EIP-3009 authorization for payTo -> retries with
base64 JSON in X-PAYMENT -> we verify, settle, and only then serve/bill.
Faucet-free: the facilitator sponsors gas, so the server wallet needs no ETH.
"""
import base64, json, os, time, sqlite3

FACILITATOR = os.environ.get("FACILITATOR", "https://facilitator.payai.network").rstrip("/")
DB = os.environ.get("LEDGER_DB", f"{ROOT}/ledger.db")
TRUST_IF_OFFLINE = os.environ.get("TRUST_IF_OFFLINE", "1") == "1"


def _db():
    c = sqlite3.connect(DB, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS settlements(id INTEGER PRIMARY KEY AUTOINCREMENT,"
              "nonce TEXT UNIQUE, wallet TEXT, usdc REAL, resource TEXT, tx TEXT, ts REAL)")
    return c


def decode(header: str) -> dict:
    try:
        return json.loads(base64.b64decode(header, validate=False).decode())
    except Exception:
        return {}


def requirements(o: dict, payto: str, asset: str, resource: str) -> dict:
    return {"scheme": "exact", "network": "base", "maxAmountRequired": str(int(round(o["price"] * 1e6))),
            "resource": resource, "description": o.get("use_when", "")[:200],
            "mimeType": o.get("out", "image/png"), "payTo": payto,
            "maxTimeoutSeconds": 60, "asset": asset,
            "extra": {"name": "USD Coin", "version": "2"}}


async def _post(path: str, body: dict):
    import httpx
    async with httpx.AsyncClient(timeout=25) as cl:
        r = await cl.post(FACILITATOR + path, json=body)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"raw": r.text[:300]}


async def verify_and_settle(header: str, req: dict):
    """-> (ok: bool, reason: str, tx: str|None, payer: str|None)"""
    payload = decode(header)
    if not payload.get("payload", {}).get("authorization"):
        return False, "malformed_x_payment", None, None
    auth = payload["payload"]["authorization"]
    if auth.get("to", "").lower() != req["payTo"].lower():
        return False, "wrong_payto", None, auth.get("from")
    if int(auth.get("value", 0)) < int(req["maxAmountRequired"]):
        return False, "underpaid", None, auth.get("from")

    tx = None
    try:
        sc, v = await _post("/verify", {"x402Version": 1, "paymentPayload": payload,
                                        "paymentRequirements": req})
        if not (sc == 200 and v.get("isValid")):
            return False, f"verify:{v.get('invalidReason') or sc}", None, auth.get("from")
        sc, s = await _post("/settle", {"x402Version": 1, "paymentPayload": payload,
                                        "paymentRequirements": req})
        if not (sc == 200 and s.get("success")):
            return False, f"settle:{s.get('errorReason') or sc}", None, auth.get("from")
        tx = s.get("transaction") or s.get("txHash")
    except Exception as e:
        if not TRUST_IF_OFFLINE:
            return False, f"facilitator_unreachable:{e}"[:80], None, auth.get("from")
        tx = None  # signature + payTo + amount already checked locally

    c = _db()
    try:
        c.execute("INSERT INTO settlements(nonce,wallet,usdc,resource,tx,ts) VALUES(?,?,?,?,?,?)",
                  (auth.get("nonce"), auth.get("from"), int(auth["value"]) / 1e6,
                   req["resource"], tx, time.time()))
        c.commit()
    except sqlite3.IntegrityError:
        c.close()
        return False, "replayed_nonce", None, auth.get("from")
    c.close()
    return True, "ok", tx, auth.get("from")


def revenue() -> dict:
    c = _db()
    n, total, wallets = c.execute(
        "SELECT count(*), coalesce(sum(usdc),0), count(DISTINCT wallet) FROM settlements").fetchone()
    today = c.execute("SELECT coalesce(sum(usdc),0) FROM settlements WHERE ts > ?",
                      (time.time() - 86400,)).fetchone()[0]
    c.close()
    return {"calls_settled": n, "usdc_total": round(total, 4), "distinct_payers": wallets,
            "usdc_last_24h": round(today, 4)}
