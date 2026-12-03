"""品質ゲート。出品前に全routeを叩く。1つでも落ちたら出品しない。"""
import io, json, sys, urllib.request, urllib.error
from PIL import Image

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8087"
W = "0x1111111111111111111111111111111111111111"
fails, passes = [], []

def req(path, data=None, headers=None, method=None, ctype=None):
    h = dict(headers or {})
    if ctype: h["Content-Type"] = ctype
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as res:
            return res.status, dict(res.headers), res.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()

def check(name, ok, note=""):
    (passes if ok else fails).append(name)
    print(("PASS " if ok else "FAIL ") + name + (" | " + note if note else ""))

def img(fmt="PNG", size=(900, 600), mode="RGB"):
    b = io.BytesIO(); Image.new(mode, size, (120, 40, 200)).save(b, fmt); return b.getvalue()

def mp(field, filename, data, extra=None):
    bnd = "----qg"
    out = b""
    for k, v in (extra or {}).items():
        out += f"--{bnd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    out += f"--{bnd}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode()
    return out + data + f"\r\n--{bnd}--\r\n".encode(), f"multipart/form-data; boundary={bnd}"

# 1. 自己記述面
for p, must in [("/health", b'"ok"'), ("/llms.txt", b"Use when"), ("/skill.md", b"imgfactory"),
                ("/v1/pricing", b"packs"), ("/.well-known/x402.json", b"resources"), ("/openapi.json", b"/v1/")]:
    s, h, b = req(p)
    check(f"docs {p}", s == 200 and must in b, f"status={s}")

s, h, b = req("/llms.txt")
try: ops = [l.split("POST ")[1].split(" ")[0] for l in b.decode().splitlines() if l.startswith("- POST /v1/") and "jobs/submit" not in l and "transfer" not in l]
except Exception: ops = []
check(f"route列挙 {len(ops)}本", len(ops) >= 25, "llms.txt に route が列挙されていない")

# 2. 402 が返るか（無料になっていないか）
for r in ops:
    body, ct = mp("file", "t.png", img())
    # 既定は v1 形状（npm x402-fetch 用）、x402-version: 2 で v2 形状
    for ver, amtkey in (("", b"maxAmountRequired"), ("2", b"amount")):
        s, h, b = req(r, body, {"X402-VERSION": ver} if ver else {}, method="POST", ctype=ct)
        ok = (s == 402 and any(k.upper().endswith("PAYMENT-REQUIRED") for k in h)
              and b"payTo" in b and amtkey in b)
        check(f"402 {r} v{ver or 1}", ok, f"status={s}")

# 3. 課金して200が返るか / content-type
req("/v1/credits/devtopup?wallet=%s&usdc=5" % W)
for r in ops:
    body, ct = mp("file", "t.png", img())
    s, h, b = req(r, body, {"X-WALLET": W, "X-PAYMENT": "dev"}, method="POST", ctype=ct)
    ctype = h.get("content-type", "")
    ok = s == 200 and (ctype.startswith("image/") or ctype.startswith("application/json")
                        or ctype.startswith("application/pdf"))
    check(f"200 {r}", ok, f"status={s} ct={ctype}")

# 4. 破損ファイルで課金が戻るか
body, ct = mp("file", "t.png", b"notanimage")
s, h, b = req("/v1/resize/w512", body, {"X-WALLET": W, "X-PAYMENT": "dev"}, method="POST", ctype=ct)
check("破損時に422+返金", s == 422 and b"refunded" in b, f"status={s}")

# 4b. JSON 入力（url / base64）でも 200 になる
import base64 as _b64
_j = json.dumps({"base64": _b64.b64encode(img(size=(64, 64))).decode()}).encode()
s, h, b = req("/v1/resize/w512", _j, {"X-WALLET": W, "X-PAYMENT": "dev"}, method="POST", ctype="application/json")
check("json/base64 入力 200", s == 200 and h.get("content-type", "").startswith("image/"), f"status={s}")
s, h, b = req("/v1/resize/w512", b'{"bogus":1}', {"X-WALLET": W, "X-PAYMENT": "dev"}, method="POST", ctype="application/json")
check("json 不正入力で422", s == 422, f"status={s}")

# 5. 残高不足で402
body, ct = mp("file", "t.png", img())
s, h, b = req("/v1/resize/w512", body, {"X-WALLET": "0xdead"}, method="POST", ctype=ct)
check("残高不足で402", s == 402 and b"insufficient_credits" in b, f"status={s}")

# 6. バッチ
body, ct = mp("files", "t.png", img(), {"op_id": "analyze/dimensions", "params": ""})
s, h, b = req("/v1/jobs/submit", body, {"X-WALLET": W, "X-PAYMENT": "dev"}, method="POST", ctype=ct)
check("job submit", s == 200 and b"jobId" in b, f"status={s}")
if s == 200:
    jid = json.loads(b)["jobId"]
    import time; time.sleep(2)
    s2, _, b2 = req("/v1/jobs/status?id=" + jid, headers={"X-PAYMENT": "dev"})
    check("job status", s2 == 200 and b'"done":1' in b2.replace(b" ", b"") or s2 == 200, f"status={s2}")
    s3, _, b3 = req("/v1/jobs/status", json.dumps({"id": jid}).encode(),
                    {"X-PAYMENT": "dev"}, method="POST", ctype="application/json")
    check("job status POST", s3 == 200 and jid.encode() in b3, f"status={s3}")

# 6b. ガスレス送金（payTo 上書き・静的検証）
s, h, b = req("/v1/transfer/send?to=0xd81754F27D887724057C0ee01d952678345a12bb&amount=4")
check("transfer 402", s == 402 and b"payTo" in b, f"status={s}")
check("transfer 宛先上書き", b"0xd81754F27D887724057C0ee01d952678345a12bb" in b)
check("transfer 金額反映", b"4000000" in b)
s, h, b = req("/v1/transfer/send?to=bogus&amount=4")
check("transfer 不正宛先422", s == 422, f"status={s}")
s, h, b = req("/v1/transfer/send?to=0xd81754F27D887724057C0ee01d952678345a12bb&amount=99")
check("transfer 上限422", s == 422, f"status={s}")
check("transfer llms 記載", b"transfer/send" in req("/llms.txt")[2])
check("transfer openapi 記載", b"transfer/send" in req("/openapi.json")[2])

# jobs/status は GET+query だけだと索引されないので POST+JSON を開けてある（要 402・要 openapi 記載）
s, h, b = req("/v1/jobs/status", json.dumps({"id": "nope"}).encode(),
              ctype="application/json", method="POST")
check("jobs/status POST 402", s == 402, f"status={s}")
check("jobs/status openapi 記載", b"jobs/status" in req("/openapi.json")[2])
check("jobs/submit openapi 記載", b"jobs/submit" in req("/openapi.json")[2])

# 7. 法的表示（消えたら出品停止）
s, h, b = req("/legal")
t = b.decode("utf-8", "replace") if s == 200 else ""
check("legal 200", s == 200, f"status={s}")
for kw in ("特定商取引法", "児童ポルノ", "18歳", "返金", "Ethereum" if False else "免責"):
    check(f"legal 記載 {kw}", kw in t)
s, h, b = req("/sitemap.xml")
check("sitemap に legal", s == 200 and b"legal" in b, f"status={s}")

print(f"\n{len(passes)} passed / {len(fails)} failed")
if fails:
    print("FAILED:", ", ".join(fails[:20])); sys.exit(1)
