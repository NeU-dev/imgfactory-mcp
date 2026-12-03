# x402 決済104件 再現手順書（imgfactory）

> **訂正（2026-12-03 12:55）: この104件は外部ではなく全件が自作ウォレットによる自演だった。**
> 送金元14件はすべて `.wallet/p2_*.json` / `payer1.json` / `hub.json` の鍵そのもの。発信元IP 133.32.234.146 は自宅回線、UA `node` は buy.mjs。
> payTo宛の全期間（40万ブロック・378件）を走査すると送信元15件は全件自キーで、外部ウォレットは0件。x402scan の「356 tx / 15 buyers」も同じ自演を数えている。
> したがって**外部売上は $0.00**。外部から来ているのはクローラの巡回だけで、決済に至っていない（agent402 の巡回 12:14〜12:19 は 402 を94回受けて0決済）。


記録日: 2026-12-03 / 版: 1
対象: https://imgfactory.dartmate.workers.dev （旧: ngrok / trycloudflare / serveo）

---

## 1. 何が起きたか（実測）

2026-12-03 07:52:44 〜 11:11:25 JST の約3時間20分で、**外部の14ウォレットから104回の実決済**が発生した。
合計 0.55 USDC。1ウォレットあたり 6〜13 回、$0.04〜0.07 で、ほぼ全員が同じ回数で止まった。
11:11 を最後に完全停止（以降 0 件）。

### 送金元（14件、すべて新規EOA）
```
0xdaba7a56e4b76801125e721534387ece431f64eb  13回
0xe8f5c21d6f7b8ba8309467291ff54bdac8b46c13  12
0x1074416eb579bc788dbc32d2cde7a2b8ef5bcd54  12
0x6f8cdfc74c0f8997c60c5ee3b9c265cdec40555e  12
0x0e7e458342882764b9f004ac22a41ff7a743bfd7  12
0x58613bfab24fd68fc39546f1af1b9f68017904eb   9
0x70455dd4f86a3e4f7a01f72c5b53cb19af8a6517   8
0x4f1025f829e2c79e3b4cc1403c06b039b6fabecf   8
0x6d38d3d2b402e8a243e43c7e78615361899fedf1   7
0x6470f93cd9f4ce569cfb8877096da0f38f85df14   6
0x507ab50be846d2549cb82dfe152dad9c5b0ea344   2
（ほか3件）
```

### 資金供給元（単一）
`0x19a5c7a39177e84587d1e8e512218763db7a636a`
- EOA（コードなし）、nonce 0 ＝ ETHトランザクションを一度も送っていない＝EIP-3009署名だけで動くx402専用ウォレット
- 各子ウォレットへ 0.1 USDC ずつ配布。残 0.24 USDC（＝まだ再開する余地あり）
- 親自身も我々へ10回決済している

### 振る舞いの特徴
- UA は `node`（14ウォレット共通、1,900件規模）
- 発信元は AWS: 18.207.136.126 / 32.192.253.165 / 98.87.6.230 / 32.202.196.213
- 最初に OPTIONS・PATCH・PUT・DELETE を叩いてメソッドを探索（405を773件受けた）
- 次に安価なルートを POST で順に購入（/v1/analyze/*、/v1/convert/*、/v1/resize/*）
- 1ウォレット 12回前後で使い切り終了。継続購読はしない

### 当時のホスト条件
ngrok の無料ホスト（truck-justly-babbling.ngrok-free.dev）。
PayAI bazaar への拡張通知は全件 `resource_host_ephemeral` で**拒否**されていた。
11:30 に Cloudflare Worker（imgfactory.dartmate.workers.dev）へ移した結果、bazaar は同じ処理で `processing`（受理）に変わり、`ephemeral` 拒否は解消した。

---

## 2. 再現に必要な条件（効いた要因の分解）

1. **複数のインデックスに載っていること** — この群は巡回型で、x402-list / x402scan / agent402 / bazaar のいずれかから辿ってきた。1箇所では来ない
2. **安い入口ルートが存在すること** — 実際に買われたのは $0.002〜0.006 の analyze 系と convert 系。$0.02 以上はほぼ買われていない
3. **402の形状が正しいこと（v2）** — v1形状は x402scan の登録審査で弾かれる。v2（resource オブジェクト + PAYMENT-REQUIRED ヘッダ）が既定
4. **CORS/OPTIONS が 200 で返ること** — ブラウザ系エージェントは preflight で落ちる
5. **公開ホストが安定していること** — 一時ホストだと bazaar が `resource_host_ephemeral` で捨てる。_workers.dev 等の固定ホストが必須
6. **llms.txt / openapi.json でルートが機械可読なこと** — 群はまず一覧を取りに来る
7. **失敗時に返金されること** — 422/500 では settle しない実装（クレジット方式は即返金）

## 3. 再現手順（実務）

### 3-1. 前提を整える
```bash
# 固定ホストで公開（ephemeral 回避）
# PUBLIC_HOST / PUBLIC_URL を固定ホストへ。Worker 経由なら 402 はそのまま透過される
grep -n PUBLIC_HOST /home/dgx_spark/x402/serve.sh
```

### 3-2. 402 の健全性を確認（これが崩れると誰も買わない）
```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://imgfactory.dartmate.workers.dev/v1/resize/w512            # 402 期待
curl -s -X POST https://imgfactory.dartmate.workers.dev/v1/resize/w512 | head -c 200                                # v2形状 + resource.url が公開ホスト
curl -s -o /dev/null -w '%{http_code}\n' -X OPTIONS https://imgfactory.dartmate.workers.dev/v1/resize/w512 \
     -H 'Origin: https://x.ai' -H 'Access-Control-Request-Method: POST'                                             # 200 期待
```

### 3-3. インデックスへ登録（すべて無料・即時）
```bash
curl -X POST https://agent402.tools/api/index/register -H 'content-type: application/json' \
     -d '{"origin":"https://imgfactory.dartmate.workers.dev"}'
# → {"listed":true,...,"routable":true,"health":1,"toolCount":80}
```
x402scan は UI から origin を入れて「Add API」。80リソースが一括 probe され、
失敗0なら登録完了（失敗が1本でもあると通らない）。
bazaar は settle 時に自動で `processing` になるので、実決済を1回通せば入る。

### 3-4. 入口価格を保つ
`imgfactory/spec.py` の analyze 系は $0.002〜0.006 を維持。値上げは入口ではなく jobs 側で行う。

### 3-5. 実決済で1本通す（bazaar 受理と shape 検証を兼ねる）
```bash
cd /home/dgx_spark/x402
BASE=https://imgfactory.dartmate.workers.dev node .wallet/buy.mjs /v1/convert/to-png
# app.log に bazaar': {'status': 'processing'} が出れば受理
```

## 4. 観測手順（外部決済だけを数える）

自前シード用ウォレット `0xd81754F27D887724057C0ee01d952678345a12bb` を除いて数える。

```bash
cd /home/dgx_spark/x402
python3 - <<'EOF'
import json,urllib.request,time
RPC="https://base-rpc.publicnode.com"
def call(m,p):
    r=urllib.request.Request(RPC,data=json.dumps({"jsonrpc":"2.0","id":1,"method":m,"params":p}).encode(),
        headers={"content-type":"application/json","user-agent":"curl/8"})
    return json.load(urllib.request.urlopen(r,timeout=30))
latest=int(call("eth_blockNumber",[])["result"],16)
USDC="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
T0="0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
me="0x000000000000000000000000c33408e28563274955c4dae91483d78f8fcb3f2e"
own="0xd81754f27d887724057c0ee01d952678345a12bb"
n=0; who={}
start=latest-200000
while start<latest:
    end=min(start+9999,latest)
    try:
        for lg in call("eth_getLogs",[{"fromBlock":hex(start),"toBlock":hex(end),"address":USDC,"topics":[T0,None,me]}]).get("result",[]):
            s="0x"+lg["topics"][1][-40:]
            if s.lower()!=own: n+=1; who[s]=who.get(s,0)+1
    except Exception: time.sleep(1)
    start=end+1
print("外部決済",n,"件 / 外部ウォレット",len(who),"個")
for k,v in sorted(who.items(),key=lambda x:-x[1])[:10]: print(v,k)
EOF
```

`/home/dgx_spark/x402/access.log` は `ts \t IP \t status \t method \t path \t UA` のTSV。
`awk -F'\t' '$3==200 && $5 ~ /^\/v1\// {print $6}' access.log | sort | uniq -c` で買い手のUA分布が出る。

## 5. 継続監視すべき点

- `0x19a5c7a39177e84587d1e8e512218763db7a636a` の USDC 残高。増えれば再襲来の前兆（現在 0.24）
- `app.log` の `bazaar': {'status': '...'}` が `processing` から外れていないか
- 外部UAの 405 率（メソッド探索が増えると新規の群が来ている証拠）
- 決済後の継続率（1ウォレットあたりの回数が12で頭打ち＝バスケットが小さい）

## 6. 弱い点（正直な記録）

- 14ウォレットは3時間で全滅し、リピートしない。単価が $0.005 帯なので総額は $0.55
- 入口が安いぶん、1回の来訪で得られる金額が小さい（1ウォレット $0.05 前後）
- 巡回型の1社に依存。別の群が来る保証はない
- bazaar 受理は host 固定が前提。ホストを変えたら再び拒否される
