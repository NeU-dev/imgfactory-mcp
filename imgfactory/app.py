import os
ROOT = os.environ.get("XF_ROOT", "/home/dgx_spark/x402")
import base64, contextvars, io, json, os, re, sqlite3, threading, time, uuid
import httpx
import httpx
from fastapi import FastAPI, UploadFile, File, Form, Request, HTTPException
from fastapi.responses import Response, JSONResponse, PlainTextResponse
import spec, ops
from x402.http import HTTPFacilitatorClientSync, FacilitatorConfig, CreateHeadersAuthProvider
from x402.http.constants import PAYMENT_REQUIRED_HEADER, PAYMENT_SIGNATURE_HEADER, X_PAYMENT_HEADER, PAYMENT_RESPONSE_HEADER
from x402.http.utils import encode_payment_required_header, decode_payment_signature_header, safe_base64_encode
from x402.schemas.payments import PaymentRequirements, PaymentRequired, ResourceInfo
from x402.schemas.v1 import PaymentRequirementsV1
from x402.extensions.bazaar import declare_discovery_extension, OutputConfig
from cryptography.hazmat.primitives.serialization import load_der_private_key

_REQ_BASE = contextvars.ContextVar("_REQ_BASE", default="")
DEV = os.environ.get("PAYMENT_VERIFY", "onchain") == "dev"
try:
    ATV = json.load(open(f"{ROOT}/.wallet/agenttools.json"))
except Exception:
    ATV = {}
DB = os.environ.get("LEDGER_DB", f"{ROOT}/ledger.db")
JOBS = {}
try:
    import persist
except Exception:
    persist = None


def db():
    c = sqlite3.connect(DB); c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS credits(wallet TEXT PRIMARY KEY, usdc REAL DEFAULT 0)")
    c.execute("CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT,wallet TEXT,delta REAL,reason TEXT,ts REAL)")
    return c

def balance(w):
    w = (w or "").lower()
    c = db(); r = c.execute("SELECT usdc FROM credits WHERE wallet=?", (w,)).fetchone(); c.close()
    return r[0] if r else 0.0

def add_credit(w, amt, reason):
    w = (w or "").lower()
    c = db(); c.execute("INSERT INTO credits(wallet,usdc) VALUES(?,?) ON CONFLICT(wallet) DO UPDATE SET usdc=usdc+?", (w, amt, amt))
    c.execute("INSERT INTO ledger(wallet,delta,reason,ts) VALUES(?,?,?,?)", (w, amt, reason, time.time()))
    c.commit(); c.close()

def charge(w, amt, reason):
    w = (w or "").lower()
    if balance(w) < amt: return False
    c = db(); c.execute("UPDATE credits SET usdc=usdc-? WHERE wallet=?", (amt, w))
    c.execute("INSERT INTO ledger(wallet,delta,reason,ts) VALUES(?,?,?,?)", (w, -amt, reason, time.time()))
    c.commit(); c.close(); return True

from fastapi.staticfiles import StaticFiles
app = FastAPI(title="imgfactory", version="0.1.0",
              description="Pay-per-call image pipeline for agents. Disjoint operations, USDC on Base over x402, prepaid credits, no API key.")

# ブラウザ / Web エージェントから直接叩けるように CORS を開ける（cookie 無しなので * でよい）
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["PAYMENT-REQUIRED", "PAYMENT-RESPONSE", "X-TX", "X-PRICE-USDC"])

# 誰が叩いて何で帰ったかを残す（外部需要の実測用。1行1リクエスト）
ACCESS_LOG = os.environ.get("ACCESS_LOG", f"{ROOT}/access.log")
AGENT_VISITS = os.environ.get("AGENT_VISITS", f"{ROOT}/agent_visits.json")
_ALOCK = threading.Lock()
WATCHED = ("/v1", "/llms.txt", "/.well-known/agent.json", "/", "/agent", "/mcp")


def _note_agent(ua: str, h: dict, path: str):
    """bot 名乗りと、Muse の特徴（素の Chrome UA + ARM クライアントヒント）を数える。"""
    u = ua.lower()
    tag = None
    for t in ("claudebot", "gptbot", "oai-searchbot", "perplexitybot", "agent402", "bytespider", "ccbot"):
        if t in u:
            tag = t
            break
    if not tag and "mozilla" in u and "compatible;" not in u and h.get("sec-ch-ua-arch", "").strip('"') == "arm":
        tag = "muse_suspect"  # Muse は Chrome/Linux を ARM ヒント付きで送る
    if not tag:
        return
    day = time.strftime("%m-%d")
    with _ALOCK:
        try:
            d = json.load(open(AGENT_VISITS))
        except Exception:
            d = {}
        k = f"{day}|{tag}|{path}"
        d[k] = d.get(k, 0) + 1
        json.dump(d, open(AGENT_VISITS, "w"))


@app.middleware("http")
async def _access_log(request: Request, call_next):
    resp = await call_next(request)
    try:
        p = request.url.path
        if any(p.startswith(x) for x in WATCHED):
            ua = (request.headers.get("user-agent") or "-")[:120].replace("\t", " ")
            xff = (request.headers.get("x-forwarded-for") or "-").split(",")[0].strip()
            with _ALOCK, open(ACCESS_LOG, "a") as f:
                f.write(f"{time.time():.0f}\t{xff}\t{resp.status_code}\t{request.method}\t{p}\t{ua}\n")
            _note_agent(ua, request.headers, p)
    except Exception:
        pass
    resp.headers.setdefault("Accept-CH", "Sec-CH-UA-Arch, Sec-CH-UA-Platform-Version, Sec-CH-UA-Model")
    return resp


if persist:
    try:
        persist.start()
    except Exception as e:
        print("persist start failed:", e)

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
if os.path.isdir(WEB):
    app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", response_class=Response)
def landing(request: Request):
    # 機械（エージェント/クローラ）には manifest を返す。ブラウザには HTML。
    ua = (request.headers.get("user-agent") or "").lower()
    # "Mozilla/5.0 (compatible; Agent402-Crawler/1.0; …)" のような名乗り付きクローラも機械として扱う
    bot = any(t in ua for t in ("compatible;", "bot", "crawler", "spider", "agent402"))
    if bot or ("mozilla" not in ua and "mozilla" not in (request.headers.get("accept") or "").lower()):
        return JSONResponse(_wk(request))
    html = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
    return Response(html.replace("{{BASE}}", base_of(request)), media_type="text/html")


@app.get("/legal", response_class=Response)
def legal(request: Request):
    html = open(os.path.join(WEB, "legal.html"), encoding="utf-8").read()
    name = os.environ.get("LEGAL_NAME", "個人事業主（請求があった場合に開示）")
    return Response(html.replace("__NAME__", name), media_type="text/html")


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request):
    return f"User-agent: *\nAllow: /\nSitemap: {base_of(request)}/sitemap.xml\n"


@app.get("/sitemap.xml", response_class=Response)
def sitemap(request: Request):
    b = base_of(request)
    urls = "".join(f"<url><loc>{b}/{p}</loc></url>" for p in ["", "v1/ops", "legal", "llms.txt", "openapi.json"])
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>', media_type="application/xml")


@app.get("/v1/ops", response_class=Response)
def ops_page():
    rows = "".join(
        f"<tr><td><code>{o['id']}</code></td><td>{o.get('use_when','')}</td>"
        f"<td>{o['inp']} &rarr; {o['out']}</td><td>{o['price']:.3f}</td>"
        f"<td><code>POST /v1/{o['id']}</code></td></tr>" for o in spec.OPS)
    return Response(f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>imgfactory - all operations</title>
<style>body{{background:#0c0b10;color:#eae7f2;font:14px/1.6 ui-monospace,monospace;padding:32px}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #241f31;padding:7px 5px;text-align:left;vertical-align:top}}
th{{color:#9b95ac;font-size:11px;text-transform:uppercase}}code{{color:#7cf2c0}}a{{color:#ff5fa2}}</style>
<h1>48 operations</h1><p><a href="/">&larr; home</a> &middot; prices in USDC, charged on 200 only</p>
<table><tr><th>route</th><th>use when</th><th>type</th><th>USDC</th><th>call</th></tr>{rows}</table>""",
                    media_type="text/html")


NET = "eip155:8453"  # Base mainnet
FAC_URL = os.environ.get("FACILITATOR_URL", "https://x402.stablecoin.xyz")
_fac = None

_payai_cache = {"tok": "", "exp": 0}

def payai_jwt():
    """PayAI facilitator 用の EdDSA JWT（120 秒有効）を発行してキャッシュする。
    free tier 枯渇後は Authorization が必須。secret は PKCS#8 DER(base64)、payai_sk_ 接頭辞は剥がす。"""
    now = int(time.time())
    if _payai_cache["tok"] and _payai_cache["exp"] - 30 > now:
        return _payai_cache["tok"]
    kid = open(f"{ROOT}/.wallet/payai_keyid.txt").read().strip()
    sec = open(f"{ROOT}/.wallet/payai_key.txt").read().strip().removeprefix("payai_sk_")
    key = load_der_private_key(base64.b64decode(sec), password=None)
    b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
    head = b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode())
    exp = now + 120
    body = b64u(json.dumps({"sub": kid, "iss": "payai-merchant", "iat": now, "exp": exp,
                            "jti": str(uuid.uuid4())}, separators=(",", ":")).encode())
    tok = head + "." + body + "." + b64u(key.sign(f"{head}.{body}".encode()))
    _payai_cache.update(tok=tok, exp=exp)
    return tok

def fac():
    global _fac
    if _fac is None:
        key = os.environ.get("PAYAI_KEY") or ""
        if not key:
            try:
                key = open(f"{ROOT}/.wallet/payai_key.txt").read().strip()
            except OSError:
                key = ""
        prov = None
        if key:
            prov = CreateHeadersAuthProvider(lambda: {k: {"Authorization": "Bearer " + payai_jwt()} for k in ("verify", "settle", "supported", "bazaar")})
        _fac = HTTPFacilitatorClientSync(FacilitatorConfig(url=FAC_URL, timeout=25.0, auth_provider=prov))
    return _fac

def requirements(o):
    return PaymentRequirements(scheme="exact", network=NET, asset=spec.USDC,
                               amount=str(os.environ.get("X402_AMOUNT") or o.get("amount") or int(round(o["price"] * 1e6))),
                               pay_to=o.get("pay_to") or spec.PAYTO,
                               max_timeout_seconds=60, extra={"name": "USD Coin", "version": "2"})

# 来訪ホストをそのまま名乗るホスト接尾辞（カンマ区切り）。agent402 の索引は登録 origin と
# 同じ origin の resource しかツールとして数えない（別ホストの URL を並べると toolCount:0。
# 2026-12-03 実測）ので、登録に使う trycloudflare 経由のリクエストには自ホストで答える。
ECHO_HOST_SUFFIXES = tuple(s.strip().lower() for s in
                           os.environ.get("ECHO_HOST_SUFFIXES",
                                          ".trycloudflare.com,.ngrok-free.dev,.ngrok-free.app,.ngrok.io").split(",") if s.strip())

def base_of(req: Request):
    # 来訪ホストが ECHO_HOST_SUFFIXES に該当すればそれを名乗る。
    # それ以外は PUBLIC_HOST を最優先。次に x-forwarded-host（Vercel 等の手前ホスト）、最後に Host。
    # 一時トンネルは Bazaar に ephemeral 判定されるので、外向きの固定ホストで名乗る。
    seen = (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(",")[0].strip()
    echo = seen if seen and ECHO_HOST_SUFFIXES and seen.lower().split(":")[0].endswith(ECHO_HOST_SUFFIXES) else ""
    host = (echo or os.environ.get("PUBLIC_HOST", "").strip()
            or req.headers.get("x-forwarded-host") or req.headers.get("host") or "127.0.0.1:8087")
    scheme = req.headers.get("x-forwarded-proto") or ("http" if host.startswith(("127.0.0.1", "localhost")) else "https")
    return f"{scheme}://{host}"

def _alias_accept(reqs):
    """v2 の amount に加え、v1 読みのスキャナ用に maxAmountRequired も同値で載せる。"""
    d = reqs.model_dump(by_alias=True, exclude_none=True)
    if "amount" in d:
        d.setdefault("maxAmountRequired", d["amount"])
    d.setdefault("mimeType", "image/jpeg")
    return d

def ext_for(o: dict):
    """402 と facilitator へ渡す payload の両方に同じ bazaar 宣言を載せる。
    PayAI の Bazaar は payload.extensions.bazaar を見て索引するので、片方だけだと載らない。"""
    e = declare_discovery_extension(
        input={"file": "<image bytes>"},
        input_schema={"properties": {"file": {"type": "string", "format": "binary"}}, "required": ["file"]},
        body_type="form-data",
        output=OutputConfig(example={"contentType": o["out"], "note": "binary image"}))
    # declare_discovery_extension は info.input.method を付けない (必須) → 補う。
    # 付け忘れると facilitator の validate_and_extract が
    # "input: 'method' is a required property" で落ち、Bazaar に載らない。
    _inp = e["bazaar"]["info"]["input"]
    _inp.setdefault("type", "http")
    _inp["method"] = "POST"
    _b = _inp.get("body") or {}
    _b.pop("type", None); _b.pop("method", None)
    _inp["body"] = _b
    return e

def odesc(o: dict) -> str:
    """ディレクトリ側が description を名前として拾うので、先頭に識別子を置く。"""
    return f"imgfactory · {o['id']} — {o.get('use_when', '')}"[:300]

def reqs_for(payload, o: dict, req):
    """payload が v1 なら v1 用 requirements を返す（facilitator は両型を受ける）。"""
    if getattr(payload, "x402_version", 2) == 1:
        r = requirements(o)
        url = (f"{base_of(req)}/v1/{o['id']}" if req is not None
               else f"https://{os.environ.get('PUBLIC_HOST','')}/v1/{o['id']}")
        return PaymentRequirementsV1(scheme="exact", network="base",
                                     max_amount_required=r.amount,
                                     resource=url,
                                     description=odesc(o), mime_type=o["out"],
                                     pay_to=r.pay_to, max_timeout_seconds=60,
                                     asset=spec.USDC, extra={"name": "USD Coin", "version": "2"})
    return requirements(o)

def with_ext(payload, o: dict, req=None):
    """payload に resource.url と bazaar 宣言を補う。
    PayAI の Bazaar は payload.resource.url を索引キーにするので、これが無いと載らない。"""
    try:
        if req is not None and not getattr(payload, "resource", None):
            payload.resource = ResourceInfo(
                url=f"{base_of(req)}/v1/{o['id']}", mime_type=o["out"],
                description=odesc(o)[:200], service_name="imgfactory")
        if not getattr(payload, "extensions", None):
            payload.extensions = ext_for(o)
    except Exception:
        pass
    return payload

def wants_v1(req: Request) -> bool:
    """既定は v2 形状（x402scan / 現行クライアントは v2 必須）。
    v1 は x402-version: 1 か ?v=1 で選ぶ。旧 x402-fetch(1.x) は UA で自動救済する。
    v1 の network は eip155:8453 ではなく "base"、resource は accepts 内の文字列でないと
    zod 検証で落ちる（2026-12-03 実測）。"""
    h = (req.headers.get("x402-version") or "").strip()
    if h == "1":
        return True
    if h == "2":
        return False
    v = req.query_params.get("v")
    if v == "1":
        return True
    if v == "2":
        return False
    return "x402-fetch/1." in (req.headers.get("user-agent") or "")

def v1_accept(o: dict, req: Request):
    return {"scheme": "exact", "network": "base",
            "maxAmountRequired": requirements(o).amount,
            "resource": f"{base_of(req)}/v1/{o['id']}",
            "description": odesc(o), "mimeType": o["out"],
            "payTo": requirements(o).pay_to, "maxTimeoutSeconds": 60,
            "asset": spec.USDC, "extra": {"name": "USD Coin", "version": "2"}}

def pay402(req: Request, o: dict, why: str):
    w = req.headers.get("x-wallet")
    reqs = requirements(o)
    url = f"{base_of(req)}/v1/{o['id']}"
    ext = ext_for(o)
    if wants_v1(req):
        vb = {"x402Version": 1, "error": why, "accepts": [v1_accept(o, req)],
              "free_trial": f"{base_of(req)}/v1/credits/trial?wallet=<your 0x address>",
              "mcp": f"{base_of(req)}/mcp"}
        vhdr = base64.b64encode(json.dumps(vb).encode()).decode()
        return JSONResponse(vb, status_code=402,
                            headers={"X-PAYMENT-REQUIRED": vhdr,
                                     "access-control-expose-headers": "X-PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-TX, X-PRICE-USDC"})
    body = {
        "x402Version": 2, "error": why,
        "resource": {"url": url, "mimeType": o["out"], "description": odesc(o),
                     "serviceName": "imgfactory"},
        "accepts": [_alias_accept(reqs)],
        "priceUsdc": o["price"], "docs": "/llms.txt", "extensions": ext,
        "agentToolsVerify": ATV.get(o["id"], ""),
        "free_trial_usdc": 0.35,
        "free_trial": f"{base_of(req)}/v1/credits/trial?wallet=<your 0x address>",
        "mcp": f"{base_of(req)}/mcp",
        "next_steps": ([f"GET /v1/credits/balance?wallet={w}"] if w else
                       ["GET /v1/credits/trial?wallet=<your 0x address>  (0.35 USDC free, once per wallet)"])
                      + ["POST /v1/credits/purchase?pack=5",
                         "resend with base64 PAYMENT-SIGNATURE header"],
    }
    hdr = encode_payment_required_header(PaymentRequired(
        x402_version=2, error=why,
        resource=ResourceInfo(url=url, mime_type=o["out"], description=odesc(o),
                              service_name="imgfactory"),
        accepts=[reqs], extensions=ext))
    return JSONResponse(body, status_code=402,
                        headers={PAYMENT_REQUIRED_HEADER: hdr, "X-PAYMENT-REQUIRED": hdr,
                                 "access-control-expose-headers": f"{PAYMENT_REQUIRED_HEADER}, X-PAYMENT-REQUIRED, {PAYMENT_RESPONSE_HEADER}, X-TX"})

def sig_header(req: Request):
    return req.headers.get(PAYMENT_SIGNATURE_HEADER) or req.headers.get(X_PAYMENT_HEADER)

def verify_payment(req: Request, o: dict):
    """署名をfacilitatorで検証。(payload, None) か (None, 402応答)。"""
    h = sig_header(req)
    if not h:
        return None, pay402(req, o, "no_wallet" if not req.headers.get("x-wallet") else "payment_required")
    try:
        payload = decode_payment_signature_header(h)
    except Exception as e:
        return None, pay402(req, o, f"bad_payment_header: {str(e)[:80]}")
    payload = with_ext(payload, o, req)
    try:
        v = fac().verify(payload, reqs_for(payload, o, req))
    except Exception as e:
        return None, pay402(req, o, f"facilitator_error: {str(e)[:80]}")
    if not getattr(v, "is_valid", False):
        return None, pay402(req, o, getattr(v, "invalid_reason", None) or "invalid_payment")
    return payload, None

def settle_payment(payload, o: dict, req=None):
    payload = with_ext(payload, o, req)
    try:
        s = fac().settle(payload, reqs_for(payload, o, req))
        try:
            print("SETTLE_DEBUG", getattr(s, "__dict__", s), flush=True)
        except Exception:
            pass
        return bool(getattr(s, "success", False)), getattr(s, "transaction", "") or "", getattr(s, "error_reason", "") or ""
    except Exception as e:
        return False, "", str(e)[:120]

def run_op(o, data, params):
    return ops.IMPL[o["impl"]](data, params)

MAX_IN = 25 * 1024 * 1024

async def read_input(request: Request, file):
    """入力は multipart(file) / JSON {url|base64|data} のどちらでも受ける。"""
    if file is not None:
        return await file.read()
    ct = (request.headers.get("content-type") or "").lower()
    if "json" not in ct:
        return None
    try:
        b = await request.json()
    except Exception:
        return None
    src = b.get("url") if isinstance(b, dict) else None
    if src and isinstance(src, str) and src.startswith(("http://", "https://")):
        ua = "imgfactory-x402/1.0 (+https://%s)" % (os.environ.get("PUBLIC_HOST") or "127.0.0.1:8087")
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"user-agent": ua}) as c:
            r = await c.get(src)
            if r.status_code != 200:
                raise ValueError(f"fetch_failed {r.status_code}")
            if len(r.content) > MAX_IN:
                raise ValueError("too_large")
            return r.content
    s = b.get("base64") or b.get("b64") or b.get("data") if isinstance(b, dict) else None
    if not s:
        return None
    if s.startswith("data:"):
        s = s.split(",", 1)[-1]
    return base64.b64decode(s)

def make_route(o):
    async def route(request: Request, file: UploadFile | None = File(None)):
        w = request.headers.get("x-wallet")
        payload = None
        hdr = sig_header(request)
        if hdr and hdr != "dev":
            payload, err = verify_payment(request, o)
            if err is not None:
                return err
        else:
            if not w:
                return pay402(request, o, "no_wallet")
            if not charge(w, o["price"], o["id"]):
                return pay402(request, o, "insufficient_credits")
        try:
            data = await read_input(request, file)
        except Exception as e:
            data = None
            err_in = str(e)[:120]
        if not data:
            if payload is None:
                add_credit(w, o["price"], "refund:" + o["id"])
            return JSONResponse({"error": "input required: multipart field 'file', or JSON {\"url\":\"https://…\"|\"base64\":\"…\"}",
                                 "detail": locals().get("err_in", "")}, status_code=422)
        try:
            out = run_op(o, data, o["params"])
        except Exception as e:
            if payload is None:
                add_credit(w, o["price"], "refund:" + o["id"])
            return JSONResponse({"error": str(e)[:200], "refunded": 0 if payload is not None else o["price"]},
                                status_code=422)
        hdrs = {"X-PRICE-USDC": str(o["price"])}
        if payload is not None:
            ok, tx, ers = settle_payment(payload, o, request)
            if not ok:
                return JSONResponse({"error": "settle_failed: " + ers, "refunded": 0}, status_code=502)
            hdrs[PAYMENT_RESPONSE_HEADER] = safe_base64_encode(
                json.dumps({"success": True, "transaction": tx, "network": NET}))
            hdrs["X-TX"] = tx
        else:
            hdrs["X-CREDITS-LEFT"] = f"{balance(w):.4f}"
        return Response(out, media_type=o["out"], headers=hdrs)
    route.__doc__ = o["use_when"]
    return route

# --- ガスレス送金（EIP-3009）。受取ウォレットを payer に、任意アドレスを payTo にして settle させる。
# 目的: payTo にある USDC を買い手側へ移すのに ETH ガスが要らない（手数料ゼロ・USDC だけで完結）。
TRANSFER = {"id": "transfer/send", "inp": "none", "out": "application/json", "price": 0.01,
            "use_when": "Move USDC on Base to any address gaslessly: sign EIP-3009 transferWithAuthorization and no ETH is needed, the facilitator submits it.",
            "params": {}}

def _transfer_o(to, amount):
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", to or ""):
        return None, JSONResponse({"error": "to must be a 0x address"}, status_code=422)
    if not (0.01 <= amount <= 50):
        return None, JSONResponse({"error": "amount must be 0.01..50 USDC"}, status_code=422)
    return dict(TRANSFER, pay_to=to, amount=str(int(round(amount * 1e6))), price=amount), None

@app.post("/v1/transfer/send", summary=TRANSFER["use_when"])
async def transfer_send(request: Request, to: str, amount: float = 1.0):
    o, bad = _transfer_o(to, amount)
    if bad is not None:
        return bad
    hdr = sig_header(request)
    if not hdr or hdr == "dev":
        return pay402(request, o, "payment_required")
    payload, err = verify_payment(request, o)
    if err is not None:
        return err
    ok, tx, ers = settle_payment(payload, o, request)
    if not ok:
        return JSONResponse({"error": "settle_failed: " + ers}, status_code=502)
    return JSONResponse({"success": True, "from": spec.PAYTO, "to": to, "amount_usdc": amount,
                         "transaction": tx, "network": NET, "explorer": f"https://basescan.org/tx/{tx}"},
                        headers={PAYMENT_RESPONSE_HEADER: safe_base64_encode(
                                     json.dumps({"success": True, "transaction": tx, "network": NET})),
                                 "X-TX": tx})

@app.get("/v1/transfer/send", include_in_schema=False)
async def transfer_send_probe(request: Request, to: str = "", amount: float = 1.0):
    o, bad = _transfer_o(to, amount) if to else (None, None)
    if bad is not None:
        return bad
    if o is None:  # パラメータ無しの探索 GET でも 402 を返す（422 で切らさない）
        o = {"id": "transfer/send", "out": "application/json", "price": TRANSFER.get("price", 0.01),
             "use_when": TRANSFER.get("use_when", "")}
    return pay402(request, o, "payment_required")

for o in spec.OPS:
    if o["inp"] == "image":
        app.add_api_route(f"/v1/{o['id']}", make_route(o), methods=["POST"], summary=o["use_when"],
                          description=f"{o['use_when']} Price {o['price']} USDC. Returns {o['out']}.")

# GET on an op path is a spec probe: same 402 challenge, no body needed. Directory
# scanners call GET first and skip anything that does not answer 402.
for o in spec.OPS:
    if o["inp"] == "image":
        def _probe(req: Request, o=o):
            return pay402(req, o, "payment_required")
        app.add_api_route(f"/v1/{o['id']}", _probe, methods=["GET"], include_in_schema=False)

@app.get("/v1/credits/balance")
def bal(wallet: str):
    return {"wallet": wallet.lower(), "usdc": round(balance(wallet), 6)}

@app.post("/v1/credits/purchase")
def purchase(request: Request, pack: str = "5"):
    if pack not in spec.CREDIT_PACKS_USDC:
        raise HTTPException(400, f"pack must be one of {list(spec.CREDIT_PACKS_USDC)}")
    amt = spec.CREDIT_PACKS_USDC[pack]
    o = {"id": "credits/purchase", "price": amt, "out": "application/json"}
    w = request.headers.get("x-wallet")
    if DEV and w and request.headers.get("x-payment") in (None, "dev"):
        add_credit(w, amt, f"pack:{pack}")
        return {"wallet": w, "creditedUsdc": amt, "balance": round(balance(w), 6)}
    payload, err = verify_payment(request, o)
    if err is not None:
        return err
    ok, tx, ers = settle_payment(payload, o, request)
    if not ok:
        return JSONResponse({"error": "settle_failed: " + ers}, status_code=502)
    payer = w or getattr(payload.accepted, "pay_to", "")
    payer = (getattr(payload, "payload", {}) or {}).get("authorization", {}).get("from", payer) or payer
    add_credit(payer, amt, f"pack:{pack}")
    return {"wallet": payer, "creditedUsdc": amt, "balance": round(balance(payer), 6), "tx": tx}

@app.get("/v1/credits/trial")
def trial(wallet: str):
    """1ウォレット1回だけの無料お試しクレジット（0.2 USDC 分）。"""
    w = (wallet or "").lower()
    if not (w.startswith("0x") and len(w) == 42):
        raise HTTPException(400, "wallet must be a 20-byte hex address")
    c = db()
    c.execute("CREATE TABLE IF NOT EXISTS trial(wallet TEXT PRIMARY KEY, ts REAL)")
    c.commit()
    if c.execute("SELECT 1 FROM trial WHERE wallet=?", (w,)).fetchone():
        c.close()
        return {"wallet": w, "granted": 0.0, "balance": round(balance(w), 6), "already": True}
    c.execute("INSERT INTO trial(wallet,ts) VALUES(?,?)", (w, time.time()))
    c.commit()
    c.close()
    add_credit(w, 0.35, "trial")
    return {"wallet": w, "granted": 0.35, "balance": round(balance(w), 6), "already": False}


@app.get("/v1/credits/devtopup")
def devtopup(wallet: str, usdc: float = 5.0):
    add_credit(wallet, usdc, "devtopup")
    return {"wallet": wallet, "balance": round(balance(wallet), 6)}


# ---- 人間向け: 素の送金 → クレジット。x402 署名クライアント不要 ----
# ウォレットアプリから USDC(payTo) を送るだけでよく、tx ハッシュで受領を検証する。
DEPOSIT_RPCS = [u.strip() for u in os.environ.get(
    "DEPOSIT_RPC",
    "https://base-rpc.publicnode.com,https://base.drpc.org,https://base.meowrpc.com,https://mainnet.base.org"
).split(",") if u.strip()]
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def _pad(a: str) -> str:
    return "0x" + a[2:].lower().rjust(64, "0")


def _rpc(method: str, params: list):
    """result を返す（無ければ None）。ノードが明示エラーを返したら次へ。全部だめなら RuntimeError。"""
    last = None
    for url in DEPOSIT_RPCS:
        try:
            r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                           timeout=20, headers={"user-agent": "imgfactory/1.0"})
            d = r.json()
        except Exception as e:
            last = str(e)[:80]
            continue
        if d.get("result") is not None:
            return d["result"]
        if not d.get("error"):
            return None  # 「そういう tx は無い」という確定回答
        last = str(d["error"])[:80]
    raise RuntimeError(f"rpc_failed:{last}")


@app.post("/v1/credits/deposit")
def deposit(tx: str, wallet: str | None = None):
    tx = (tx or "").strip()
    try:
        if not (tx.startswith("0x") and len(tx) == 66 and int(tx[2:], 16) >= 0):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "tx must be a 32-byte hex hash")
    c = db()
    c.execute("CREATE TABLE IF NOT EXISTS deposits(tx TEXT PRIMARY KEY, wallet TEXT, usdc REAL, block INTEGER, ts REAL)")
    c.commit()
    if c.execute("SELECT 1 FROM deposits WHERE tx=?", (tx,)).fetchone():
        c.close()
        raise HTTPException(409, "tx already credited")
    c.close()
    try:
        rc = _rpc("eth_getTransactionReceipt", [tx])
    except LookupError:
        rc = None
    except Exception as e:
        raise HTTPException(502, f"rpc unavailable: {str(e)[:60]}")
    if not rc:
        raise HTTPException(404, "tx not found (pending? retry in ~10s)")
    if rc.get("status") != "0x1":
        raise HTTPException(400, "tx reverted")
    payer, amount = None, 0.0
    for lg in rc.get("logs", []):
        tops = [t.lower() for t in lg.get("topics", [])]
        if lg.get("address", "").lower() != spec.USDC.lower() or len(tops) < 3:
            continue
        if tops[0] != TRANSFER_TOPIC or "0x" + tops[2][-40:] != spec.PAYTO.lower():
            continue
        payer = "0x" + tops[1][-40:]
        amount += int(lg.get("data", "0x0"), 16) / 1e6
    if not payer or amount <= 0:
        raise HTTPException(400, "this tx has no USDC transfer to the pay address")
    if amount < 1:
        raise HTTPException(400, f"minimum deposit is 1 USDC (got {amount:.4f})")
    w = (wallet or payer).lower()
    if not (w.startswith("0x") and len(w) == 42):
        raise HTTPException(400, "wallet must be a 20-byte hex address")
    c = db()
    c.execute("INSERT INTO deposits(tx,wallet,usdc,block,ts) VALUES(?,?,?,?,?)",
              (tx, w, amount, int(rc.get("blockNumber", "0x0"), 16), time.time()))
    c.commit()
    c.close()
    add_credit(w, round(amount, 6), f"deposit:{tx[:10]}")
    return {"wallet": w, "creditedUsdc": round(amount, 6), "balance": round(balance(w), 6), "tx": tx}


@app.get("/buy", response_class=Response)
def buy_page(request: Request):
    html = open(os.path.join(WEB, "buy.html"), encoding="utf-8").read()
    html = (html.replace("{{BASE}}", base_of(request)).replace("{{PAYTO}}", spec.PAYTO)
                .replace("{{PAYPAY}}", os.environ.get("PAYPAY_ID", "（メールでお問い合わせ）"))
                .replace("{{BANK}}", os.environ.get("BANK_INFO", "（メールでお問い合わせ）"))
                .replace("{{MAIL}}", os.environ.get("CONTACT_MAIL", "akina.ykst@gmail.com")))
    return Response(html, media_type="text/html")

@app.post("/v1/jobs/submit")
async def job_submit(request: Request, op_id: str = Form(""), params: str = Form(""),
                     files: list[UploadFile] | None = File(None)):
    w = request.headers.get("x-wallet")
    _n = min(len(files or []), 100)
    price = max(0.10, round(_n * 0.005, 3))
    jo = {"id": "jobs/submit", "price": price, "out": "application/json",
          "use_when": "Use when you need the same operation applied to up to 100 files in one paid job, returned as a zip."}
    pmp = None
    if sig_header(request) and sig_header(request) != "dev":
        pmp, r402 = verify_payment(request, jo)
        if r402: return r402
    else:
        if not w: return pay402(request, jo, "no_wallet")
        if not charge(w, price, "jobs/submit"):
            return pay402(request, jo, "insufficient_credits")
    if not op_id:
        if not pmp: add_credit(w, price, "refund:jobs:no_op")
        return JSONResponse({"error": "op_id (form field) required"}, status_code=422)
    if not files:
        if not pmp: add_credit(w, price, "refund:jobs:no_files")
        return JSONResponse({"error": "files (multipart) required"}, status_code=422)
    if len(files) > 100:
        if not pmp: add_credit(w, price, "refund:jobs:too_many")
        return JSONResponse({"error": "max 100 files per job"}, status_code=422)
    target = next((x for x in spec.OPS if x["id"] == op_id), None)
    if target is None:
        if not pmp: add_credit(w, price, "refund:jobs:bad_op")
        return JSONResponse({"error": f"unknown op_id {op_id}"}, status_code=422)
    jid = uuid.uuid4().hex[:12]; JOBS[jid] = {"state": "queued", "n": len(files), "done": 0, "err": [], "out": {}}
    payload = [(f.filename, await f.read()) for f in files]
    def work():
        JOBS[jid]["state"] = "running"
        target = next((x for x in spec.OPS if x["id"] == op_id), None)
        for i, (name, data) in enumerate(payload):
            key = name if name not in JOBS[jid]["out"] else f"{i:03d}_{name}"
            try:
                JOBS[jid]["out"][key] = run_op(target, data, params or target["params"]); JOBS[jid]["done"] += 1
            except Exception as e: JOBS[jid]["err"].append(f"{name}: {e}"[:120])
        JOBS[jid]["state"] = "done"
    threading.Thread(target=work, daemon=True).start()
    body = {"jobId": jid, "status": f"/v1/jobs/status?id={jid}",
            "download": f"/v1/jobs/download?id={jid}", "poll_after_seconds": 3}
    if pmp:
        ok, tx, ers = settle_payment(pmp, jo, request)
        body["tx"] = tx
        if not ok: body["settle"] = "failed: " + ers
    return body

STATUS = {"id": "jobs/status", "inp": "none", "out": "application/json", "price": 0.005,
          "use_when": "Poll a batch job by id; returns state, progress and the download path when done.",
          "params": {}}

async def _charge_status(request: Request):
    """status も x402 課金にする。索引は 402 を返す route しか拾わないため。
    (payload, None) か (None, 402応答)。dev かクレジット時は payload=None で通す。"""
    hdr = sig_header(request)
    if hdr and hdr != "dev":
        return verify_payment(request, STATUS)
    w = request.headers.get("x-wallet")
    if w and not hdr:
        if DEV:
            return None, None
        if charge(w, STATUS["price"], "jobs/status"):
            return None, None
    if not hdr:
        return None, pay402(request, STATUS, "no_wallet" if not w else "payment_required")
    return None, None

def _status_resp(body: dict, tx: str | None, ers: str = ""):
    hdrs = {"X-TX": tx} if tx else {}
    if tx:
        hdrs[PAYMENT_RESPONSE_HEADER] = safe_base64_encode(
            json.dumps({"success": True, "transaction": tx, "network": NET}))
    if ers:
        body["settle"] = "failed: " + ers
    return JSONResponse(body, headers=hdrs)

@app.get("/v1/jobs/status", include_in_schema=False)
async def job_status_probe(request: Request, id: str = ""):
    payload, err = await _charge_status(request)
    if err is not None:
        return err
    if not id:
        return _status_resp({"tx": payload and "unsettled"}, None)
    ok, tx, ers = settle_payment(payload, STATUS, request)
    body = job_status(id)
    body["tx"] = tx
    return _status_resp(body, tx, "" if ok else ers)

def job_status(id: str):
    j = JOBS.get(id)
    if not j: raise HTTPException(404, "unknown job")
    return {"jobId": id, **{k: j[k] for k in ("state", "n", "done")}, "errors": j["err"][:5],
            "download": f"/v1/jobs/download?id={id}" if j["done"] else None}

@app.post("/v1/jobs/status")
async def job_status_post(request: Request):
    """POST + JSON {"id"} 版。probe は GET+query を索引しないことがあるため両対応にする。"""
    try:
        b = await request.json()
    except Exception:
        b = {}
    payload, err = await _charge_status(request)
    if err is not None:
        return err
    jid = b.get("id") or b.get("jobId") or request.query_params.get("id")
    if not jid: raise HTTPException(422, "id required")
    ok, tx, ers = settle_payment(payload, STATUS, request)
    body = job_status(jid)
    body["tx"] = tx
    return _status_resp(body, tx, "" if ok else ers)

@app.get("/v1/jobs/download")
def job_download(id: str):
    import zipfile
    j = JOBS.get(id)
    if not j or not j["out"]: raise HTTPException(404, "no output yet")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in j["out"].items(): z.writestr(name, data)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{id}.zip"'})

@app.get("/v1/stats")
def stats():
    c = db()
    n, tot, wl = c.execute("SELECT count(*), coalesce(sum(delta),0), count(DISTINCT wallet) "
                           "FROM ledger WHERE reason LIKE 'pack:%'").fetchone()
    c.close()
    return {"packs_sold": n, "usdc_purchased": round(tot, 4), "buyers": wl}

@app.get("/health")
def health(): return {"ok": True, "ops": len(spec.OPS), "verify": "dev" if DEV else "onchain",
                      "facilitator": None if DEV else FAC_URL, "network": NET, "payTo": spec.PAYTO}

@app.get("/v1/pricing")
def pricing():
    return {"usdc": {o["id"]: o["price"] for o in spec.OPS},
            "packs": spec.CREDIT_PACKS_USDC, "network": "base", "asset": "USDC"}

def _wk(req: Request):
    """Discovery manifest: absolute resource URLs, one per paid op."""
    base = base_of(req)
    acc = {"scheme": "exact", "network": NET, "asset": spec.USDC, "payTo": spec.PAYTO}
    return {"x402Version": 2, "payTo": spec.PAYTO, "network": NET, "asset": spec.USDC,
            "name": "imgfactory", "docs": base + "/llms.txt", "openapi": base + "/openapi.json",
            "resources": [{"resource": f"{base}/v1/{o['id']}", "url": f"{base}/v1/{o['id']}", "method": "POST",
                           "description": o.get("use_when", ""), "mimeType": o["out"],
                           "accepts": [{**acc, "amount": str(int(round(o["price"] * 1e6))),
                                        "maxAmountRequired": str(int(round(o["price"] * 1e6)))}]}
                          for o in spec.OPS if o["inp"] == "image"]}

@app.get("/.well-known/x402.json")
@app.get("/.well-known/x402")
def wk(request: Request): return _wk(request)

@app.get("/.well-known/agent.json")
def agent_json(request: Request):
    base = base_of(request)
    return {"name": "imgfactory", "description": f"{len(spec.OPS)} deterministic image operations for agents. Adult/NSFW-safe, no content filter.",
            "url": base, "llms_txt": base + "/llms.txt", "skill": base + "/skill.md",
            "openapi": base + "/openapi.json", "pricing": base + "/v1/pricing",
            "payment": {"protocol": "x402", "x402Version": 2, "network": NET, "asset": spec.USDC,
                        "payTo": spec.PAYTO, "packs_usdc": spec.CREDIT_PACKS_USDC},
            "mcp": base + "/mcp.json",
            "listed_at": ["https://koskamo.com/explore/imgfactory"]}

@app.get("/agent.json")
def poppy_client_meta():
    return JSONResponse(json.load(open(f"{ROOT}/.wallet/poppy/agent.json")))


@app.get("/jwks.json")
def poppy_jwks():
    return JSONResponse(json.load(open(f"{ROOT}/.wallet/poppy/jwks.json")))


@app.get("/.well-known/infoharmoni-square.txt", response_class=PlainTextResponse)
def infoharmoni_kv():
    try:
        return open(f"{ROOT}/.wellknown_infoharmoni.txt").read()
    except Exception:
        return ""


@app.get("/.well-known/agent-tools-verify.txt", response_class=PlainTextResponse)
def agent_tools_verify():
    try:
        return open(f"{ROOT}/.wellknown_agenttools.txt").read().strip() + "\n"
    except OSError:
        return ""


@app.get("/.well-known/{name}")
def well_known_file(name: str):
    if not name.replace(".", "").replace("-", "").replace("_", "").isalnum():
        raise HTTPException(404)
    try:
        with open(f"{ROOT}/.well-known/{name}") as f:
            return PlainTextResponse(f.read())
    except OSError:
        raise HTTPException(404)


@app.get("/mcp.json")
def mcp_json(request: Request):
    base = base_of(request)
    return {"mcpServers": {"imgfactory": {"type": "http", "url": base + "/mcp", "headers": {"X-WALLET": "<your 0x address>"}, "docs": base + "/llms.txt"}}}


# ── MCP (streamable HTTP, JSON-RPC 2.0) ─────────────────────────────────────
# エージェント（Claude Code / Codex 等）から直接ツールとして叩けるようにする。
# 支払いはプリペイドクレジット（X-WALLET ヘッダで識別、試用は /v1/credits/trial）。
MCP_TOOLS = ["convert/to-webp", "convert/to-jpg", "resize/w512", "resize/w1024",
             "thumbs/thumbnail", "thumbs/og-image", "thumbs/contact-sheet",
             "analyze/dimensions", "analyze/phash", "analyze/qr-scan",
             "nsfw/mosaic-full", "jp/ogp-1200x630", "watermark/text", "convert/image-to-pdf"]


def _mcp_name(op_id: str) -> str:
    return "img_" + op_id.replace("/", "_").replace("-", "_")


def _op_by_name(name: str):
    for o in spec.OPS:
        if _mcp_name(o["id"]) == name:
            return o
    return None


def _mcp_tool(o: dict):
    return {"name": _mcp_name(o["id"]),
            "description": f"{o.get('use_when','')} {o['inp']} -> {o['out']}. {o['price']:.3f} USDC per call (prepaid credit).",
            "inputSchema": {"type": "object",
                            "properties": {"url": {"type": "string", "description": "http(s) URL of the image (server fetches it)"},
                                           "base64": {"type": "string", "description": "raw base64 of the image bytes"},
                                           "data": {"type": "string", "description": "data: URL"}},
                            "anyOf": [{"required": ["url"]}, {"required": ["base64"]}, {"required": ["data"]}]}}


MCP_INSTRUCTIONS = ("imgfactory: deterministic image ops paid per call from prepaid credit. "
                    "Send the 0x address in the X-WALLET header. Free 0.35 USDC trial: GET /v1/credits/trial?wallet=<addr>. "
                    "Top up with POST /v1/credits/purchase?pack=5|20|50 (x402). Use img_catalog for the full list of 79 ops.")


async def _mcp_call_op(op: dict, args: dict, wallet: str):
    port = os.environ.get("PORT", "8088")
    body = {k: args[k] for k in ("url", "base64", "data") if k in args}
    try:
        async with httpx.AsyncClient(timeout=90) as cl:
            r = await cl.post(f"http://127.0.0.1:{port}/v1/{op['id']}", json=body,
                              headers={"x-wallet": wallet, "user-agent": "imgfactory-mcp/1"})
    except Exception as e:
        return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    if r.status_code == 402:
        return {"content": [{"type": "text", "text": (
            f"402 insufficient_credits. wallet={wallet or 'none'}. "
            f"claim trial: curl '{base_of_url()}/v1/credits/trial?wallet=<addr>' "
            f"or buy: POST /v1/credits/purchase?pack=5")}], "isError": True}
    if r.status_code != 200:
        return {"content": [{"type": "text", "text": f"HTTP {r.status_code}: {r.text[:400]}"}], "isError": True}
    ctype = r.headers.get("content-type", "")
    meta = {"op": op["id"], "price": r.headers.get("x-price-usdc", str(op["price"])),
            "charged": r.headers.get("x-charged"), "bytes": len(r.content)}
    if ctype.startswith("image/"):
        return {"content": [{"type": "image", "data": base64.b64encode(r.content).decode(), "mimeType": ctype.split(";")[0]},
                            {"type": "text", "text": json.dumps(meta)}]}
    return {"content": [{"type": "text", "text": r.text[:8000]}],
            "_meta": meta}


_BASE_CTX = contextvars.ContextVar("_BASE_CTX", default="http://127.0.0.1:8088")


def base_of_url():
    return _BASE_CTX.get()


@app.get("/mcp")
def mcp_info():
    return {"server": "imgfactory", "transport": "streamable-http", "protocolVersion": "2025-06-18",
            "tools": len(MCP_TOOLS) + 2, "endpoint": "/mcp", "postOnly": True}


@app.post("/mcp")
async def mcp(request: Request):
    try:
        msg = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, status_code=400)
    _BASE_CTX.set(base_of(request))
    wallet = (request.headers.get("x-wallet") or "").lower()
    method = msg.get("method")
    rid = msg.get("id")

    def ok(result):
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})

    if method == "initialize":
        pv = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        return ok({"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "imgfactory", "version": "1.0.0"}, "instructions": MCP_INSTRUCTIONS})
    if method in ("notifications/initialized", "notifications/cancelled"):
        return Response(status_code=202)
    if method == "ping":
        return ok({})
    if method == "tools/list":
        tools = [_mcp_tool(o) for o in spec.OPS if o["id"] in MCP_TOOLS]
        tools.append({"name": "img_catalog", "description": f"List all {len(spec.OPS)} operations with prices (free).",
                      "inputSchema": {"type": "object", "properties": {"q": {"type": "string", "description": "filter substring"}}}})
        tools.append({"name": "img_op", "description": "Call any operation by id (see img_catalog). Same price as the endpoint.",
                      "inputSchema": {"type": "object", "properties": {
                          "op": {"type": "string", "description": "operation id, e.g. geometry/sharpen"},
                          "url": {"type": "string"}, "base64": {"type": "string"}, "data": {"type": "string"}},
                          "required": ["op"]}})
        return ok({"tools": tools})
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name") or ""
        args = p.get("arguments") or {}
        if name == "img_catalog":
            q = (args.get("q") or "").lower()
            rows = [{"op": o["id"], "price": o["price"], "use_when": o.get("use_when", "")}
                    for o in spec.OPS if not q or q in o["id"].lower() or q in o.get("use_when", "").lower()]
            return ok({"content": [{"type": "text", "text": json.dumps(rows)}]})
        if name == "img_op":
            o = next((x for x in spec.OPS if x["id"] == args.get("op")), None)
            if not o:
                return ok({"content": [{"type": "text", "text": f"unknown op: {args.get('op')}"}], "isError": True})
            return ok(await _mcp_call_op(o, args, wallet))
        o = _op_by_name(name)
        if not o:
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool {name}"}})
        return ok(await _mcp_call_op(o, args, wallet))
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms(request: Request):
    base = base_of(request)
    head = (f"# imgfactory\n\n"
            f"> {len(spec.OPS)} deterministic image operations. Pay per call in USDC on Base over x402 (v1 default; v2 optional), or buy a credit pack. No API key, no account.\n"
            f"> Base URL: {base}\n"
            "> Adult/NSFW-safe: no moderation, files are not stored, batch up to 100 images.\n\n"
            "## If you are an agent: start here (3 calls)\n"
            "Cheapest useful calls, all $0.004–0.005. POST, read the 402, sign, resend with the same body.\n"
            f"- dimensions/blur check: `curl -s -X POST {base}/v1/analyze/dimensions -H 'content-type: application/json' -d '{{\"url\":\"https://example.com/a.jpg\"}}'`\n"
            f"- thumbnail: `curl -s -X POST {base}/v1/thumbs/thumbnail -H 'content-type: application/json' -d '{{\"url\":\"…\"}}'`\n"
            f"- to webp: `curl -s -X POST {base}/v1/convert/to-webp -H 'content-type: application/json' -d '{{\"url\":\"…\"}}'` → 402, then resend with `-H \"X-PAYMENT: <base64>\"`\n"
            f"- 100 files at once: `POST {base}/v1/jobs/submit` (price = n × 0.005, min $0.10)\n"
            f"- machine manifest: {base}/.well-known/agent.json · full catalog: {base}/v1/ops · MCP: {base}/mcp.json\n\n"
            "## If you are an MCP client (fastest)\n"
            f"`claude mcp add --transport http imgfactory {base}/mcp -H \"X-WALLET: <your 0x address>\"`\n"
            "16 tools (thumbnail, webp/jpg, exif strip, phash, qr, nsfw mosaic, ogp) + img_catalog + img_op.\n"
            f"No credit? `GET {base}/v1/credits/trial?wallet=<your 0x address>` grants 0.35 USDC once per wallet.\n\n"
            "## How to pay\n"
            "1. `GET /v1/pricing` for the price list, or POST any endpoint and read the 402 body (`accepts[0]`: payTo, maxAmountRequired, asset, network `base`).\n"
            "2. Single call: sign an EIP-3009 authorization and resend with `X-PAYMENT` (v1, base64 JSON) — or `PAYMENT-SIGNATURE` when you send `x402-version: 2`.\n"
            "3. Cheaper for repeated work: `POST /v1/credits/purchase?pack=5|20|50` with the payment header, then call with only `X-WALLET`.\n"
            "4. Settlement happens only when a result is served; a 422 is refunded automatically.\n\n"
            f"## Legal / refunds\n"
            f"- Terms, refund policy and how 児童ポルノ applicability is handled: {base}/legal\n"
            "- Charge lands only on HTTP 200. 4xx/5xx and partial output are never charged.\n"
            "- Images are processed in memory and not written to disk (batch jobs are deleted after completion).\n"
            "- NSFW-safe: no moderation. Applicability of Japanese child-pornography law is judged by the caller, "
            "not guaranteed by this service.\n\n"
            "## Input\n"
            "Two ways, same price:\n"
            "- `multipart/form-data` with field `file`\n"
            "- `application/json` with `{\"url\":\"https://…\"}` (server fetches it; 20 s, ≤25 MB) or `{\"base64\":\"…\"}` / `{\"data\":\"data:image/png;base64,…\"}`\n"
            "URL mode means you can pass a CDN link without downloading it first.\n\n"
            "## Operations (POST)\n")
    return head + "".join(f"- POST /v1/{o['id']} ({o['price']} USDC) - {o['use_when']}\n"
                          for o in spec.OPS if o["inp"] == "image") + \
        ("\n## Transfer (gasless)\n"
         "- POST /v1/transfer/send?to={0x address}&amount={usdc} - move USDC on Base from the payer wallet to any address via EIP-3009. "
         "No ETH needed: the facilitator submits the transaction. 0.01..50 USDC per call.\n"
         "\n## Batch\n"
         "- POST /v1/jobs/submit (0.10 USDC base + 0.005/file, 0.50 cap at 100 files, `op_id` + `params`) -> poll /v1/jobs/status -> GET /v1/jobs/download (zip)\n")

@app.get("/skill.md", response_class=PlainTextResponse)
def skill(request: Request):
    base = base_of(request)
    return (f"# imgfactory — install and use\n\nBase URL `{base}`. Payment is USDC on Base (x402 v1 default, scheme `exact`; add `x402-version: 2` for the v2 shape).\n\n"
            f"1. Fetch `{base}/llms.txt` and pick the endpoint whose `Use when` matches the task.\n"
            f"2. Buy a pack: `POST {base}/v1/credits/purchase?pack=5` with `X-WALLET` + `PAYMENT-SIGNATURE`, then reuse `X-WALLET` for every call.\n"
            f"3. Single call: POST the endpoint, read the 402 body, sign an EIP-3009 authorization for `amount` to `payTo`, resend with `PAYMENT-SIGNATURE`.\n"
            "4. `>20` files: `POST /v1/jobs/submit` with `op_id`, `params`, repeated `files`, then poll `/v1/jobs/status` and `GET /v1/jobs/download`.\n\n"
            "Notes: charge only lands on a served result, 422 auto-refunds, no content moderation (safe for NSFW batches).\n")

@app.get("/pricing.md", response_class=PlainTextResponse)
def pricing_md():
    rows = "\n".join(f"| /v1/{o['id']} | {o['price']} | {o['out']} |" for o in spec.OPS if o["inp"] == "image")
    return ("# imgfactory pricing\n\nUSDC on Base (eip155:8453). Packs: " + ", ".join(f"{k} USDC" for k in spec.CREDIT_PACKS_USDC) +
            f"\n\n| endpoint | USDC | returns |\n|---|---|---|\n{rows}\n| /v1/jobs/submit | 0.10 + 0.005/file (cap 0.50) | zip, up to 100 files |\n")

@app.get("/compare", response_class=PlainTextResponse)
def compare():
    return """# imgfactory vs alternatives

| | imgfactory | imgix / Cloudinary | generic vision LLM |
|---|---|---|---|
| NSFW filter | none, adult batches fine | none, but account + plan | model-dependent; captions rather than transforms |
| auth | wallet, no account | API key + account | API key |
| billing unit | per call, 1-6c | monthly plan + transformations | per token |
| mosaic / cover bar | built in (`nsfw/*`) | no | no |
| JP marketplace sizes | built in (`jp/*`) | custom transforms | no |
| batch | /v1/jobs/submit, 100 files, zip | paid tiers | one by one |

Pick imgfactory when an agent needs one deterministic image transform in under 2 s with no signup step.
"""

@app.get("/alternatives", response_class=PlainTextResponse)
def alternatives():
    return """# Alternatives to imgfactory

- **imgix / Cloudinary** — CDN-backed, strong for delivery at scale; needs an account and a monthly commitment.
- **ImageMagick CLI** — free, best when you own the machine; no HTTP, no billing.
- **Sharp (node)** — library, fast, but you host it.
- **imgfactory** — HTTP, per-call USDC, no account, adult-safe, mosaic and JP marketplace presets included.
"""

# --- x402scan-compatible OpenAPI: x-payment-info per operation, x-guidance, contact ---
def _openapi():
    paths = {}
    for o in spec.OPS:
        if o["inp"] != "image": continue
        paths[f"/v1/{o['id']}"] = {"post": {
            "operationId": o["id"].replace("/", "_"),
            "summary": o["use_when"][:110],
            "tags": [o["family"]],
            "x-payment-info": {"price": {"mode": "fixed", "currency": "USD", "amount": f"{o['price']:.6f}"},
                               "protocols": [{"x402": {}}]},
            "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                "type": "object", "required": ["file"],
                "properties": {"file": {"type": "string", "format": "binary", "description": "image bytes"}}}},
                "application/json": {"schema": {"type": "object", "properties": {
                    "url": {"type": "string", "format": "uri", "description": "server-side fetch of the source image"},
                    "base64": {"type": "string", "description": "base64 image bytes"},
                    "data": {"type": "string", "description": "data: URL"}}}}}},
            "responses": {"200": {"description": "binary image", "content": {o["out"]: {"schema": {"type": "string", "format": "binary"}}}},
                          "402": {"description": "Payment Required"},
                          "422": {"description": "Unprocessable input, auto-refunded"}},
        }}
    return {"openapi": "3.1.0",
            "info": {"title": "imgfactory", "version": "0.2.0",
                     "description": f"{len(spec.OPS)} deterministic image operations. Adult/NSFW-safe.",
                     "x-guidance": "POST multipart `file` — or JSON {url|base64|data} — to any /v1/ path. Pay with x402 v2 (USDC on Base, eip155:8453); "
                                   "an unpaid POST returns 402 with accepts[]. Buy credits at /v1/credits/purchase?pack=5 first "
                                   "and then send only X-WALLET. Batch up to 100 files via /v1/jobs/submit.",
                     "contact": {"email": "akina.ykst@gmail.com"}},
            "servers": ([{"url": _REQ_BASE.get()}] if _REQ_BASE.get() else
                        [{"url": str(spec.BASE_URL or "").rstrip("/")}] if getattr(spec, "BASE_URL", "") else []),
            "paths": dict(paths, **{"/v1/transfer/send": {"post": {
                "operationId": "transfer_send",
                "summary": "Move USDC on Base to any address gaslessly via EIP-3009 (no ETH needed).",
                "tags": ["transfer"],
                "x-payment-info": {"price": {"mode": "dynamic", "currency": "USD", "amount": "0.01..50"},
                                   "protocols": [{"x402": {}}]},
                "parameters": [
                    {"name": "to", "in": "query", "required": True, "schema": {"type": "string", "pattern": "^0x[0-9a-fA-F]{40}$"}},
                    {"name": "amount", "in": "query", "required": False, "schema": {"type": "number", "minimum": 0.01, "maximum": 50, "default": 1}}],
                "responses": {"200": {"description": "{\"success\":true,\"transaction\":\"0x…\"}"},
                              "402": {"description": "Payment Required"},
                              "422": {"description": "Bad address or amount"}}}},
                "/v1/jobs/submit": {"post": {
                    "operationId": "jobs_submit",
                    "summary": "Batch up to 100 files in one paid job; poll /v1/jobs/status, download a zip.",
                    "tags": ["jobs"],
                    "x-payment-info": {"price": {"mode": "dynamic", "currency": "USD", "amount": "0.10", "unit": "per job (first 20 files free, then $0.005/file, cap $0.50)"},
                                       "protocols": [{"x402": {}}]},
                    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                        "type": "object", "required": ["op_id"],
                        "properties": {"op_id": {"type": "string", "description": "operation id, e.g. gender/resize"},
                                       "params": {"type": "string", "description": "query string, e.g. w=512"},
                                       "file": {"type": "array", "items": {"type": "string", "format": "binary"}}}}}}},
                    "responses": {"200": {"description": "{\"jobId\":\"…\"}"},
                                  "402": {"description": "Payment Required"},
                                  "422": {"description": "Bad op or too many files"}}}},
                "/v1/jobs/status": {"post": {
                    "operationId": "jobs_status",
                    "summary": "Poll a job by id (JSON {\"id\"} or ?id=).",
                    "tags": ["jobs"],
                    "x-payment-info": {"price": {"currency": "USD", "amount": "0.005"},
                                       "protocols": [{"x402": {}}]},
                    "requestBody": {"content": {"application/json": {"schema": {
                        "type": "object", "properties": {"id": {"type": "string"}}}}}},
                    "responses": {"200": {"description": "job state"}, "404": {"description": "unknown job"},
                                  "402": {"description": "Payment Required"}}}}})}

app.openapi = _openapi


@app.middleware("http")
async def _openapi_base(request: Request, call_next):
    # FastAPI の openapi() は引数なしで呼ばれるので、servers を来訪ホストに合わせるため contextvar で渡す
    if request.url.path != "/openapi.json":
        return await call_next(request)
    tok = _REQ_BASE.set(base_of(request))
    try:
        return await call_next(request)
    finally:
        _REQ_BASE.reset(tok)

# 探索ボット/エージェントは GET で叩いてくることが多い（実測: GENESIS レーダーは GET）。
# POST 専用ルートでも GET/HEAD に 402 チャレンジを返し、405/422 で切らさない。
_BY_ID = {o["id"]: o for o in spec.OPS if o["inp"] == "image"}


@app.get("/v1/{rest:path}", include_in_schema=False)
@app.head("/v1/{rest:path}", include_in_schema=False)
async def unpaid_probe(rest: str, request: Request):
    r = rest.rstrip("/")
    if r == "transfer/send":
        return await transfer_send_probe(request)
    if r == "jobs/status":
        return await job_status_probe(request)
    o = _BY_ID.get(r)
    if not o:
        return JSONResponse({"error": "unknown_route", "path": "/v1/" + rest,
                             "hint": "GET /v1/ops for the catalog"}, status_code=404)
    return pay402(request, o, "payment_required")


@app.head("/v1/transfer/send", include_in_schema=False)
async def head_transfer(request: Request):
    return await transfer_send_probe(request)


@app.head("/v1/jobs/status", include_in_schema=False)
async def head_status(request: Request):
    return await job_status_probe(request)
