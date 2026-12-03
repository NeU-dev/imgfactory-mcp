"""サンプル画像から before/after デモを作る使い捨てスクリプト。"""
from PIL import Image, ImageDraw, ImageFilter
import os, random, sys
sys.path.insert(0, ".")
import ops, spec

random.seed(7)
W, H = 900, 1200
im = Image.new("RGB", (W, H), (232, 214, 205))
d = ImageDraw.Draw(im)
for y in range(0, H, 2):
    d.line([(0, y), (W, y)], fill=(240 - y // 20, 226 - y // 24, 220 - y // 30))
d.ellipse([W // 2 - 330, 640, W // 2 + 330, 1300], fill=(238, 206, 214))
d.ellipse([W // 2 - 210, 170, W // 2 + 210, 700], fill=(247, 224, 210))
d.polygon([(W // 2 - 240, 330), (W // 2 + 240, 330), (W // 2 + 262, 720), (W // 2 - 262, 720)], fill=(46, 34, 60))
d.ellipse([W // 2 - 210, 170, W // 2 + 210, 560], fill=(247, 224, 210))
for ex in (-80, 80):
    d.ellipse([W // 2 + ex - 46, 430, W // 2 + ex + 46, 500], fill=(250, 250, 253))
    d.ellipse([W // 2 + ex - 20, 452, W // 2 + ex + 20, 492], fill=(60, 40, 70))
d.ellipse([W // 2 - 30, 565, W // 2 + 30, 600], fill=(206, 108, 126))
d.rectangle([W // 2 - 150, 780, W // 2 + 150, 1000], fill=(255, 255, 255))
for _ in range(1600):
    d.point((random.randrange(W), random.randrange(H)), fill=(random.randrange(205, 255),) * 3)
im = im.filter(ImageFilter.GaussianBlur(0.3))
SRC = "/home/dgx_spark/ai/outputs/anime_sheet/ee2b77d5c45d/ee2b77d5c45d_c246_00001_.png"
if os.path.exists(SRC):
    im = Image.open(SRC).convert("RGB")
    im.thumbnail((900, 1200))

os.makedirs("web/demo", exist_ok=True)
im.save("web/demo/sample.jpg", quality=88)
src = open("web/demo/sample.jpg", "rb").read()

picks = [("mosaic", "nsfw/mosaic-full", "lvl=18"),
         ("mosaic-box", "nsfw/mosaic-box", "lvl=18,bbox=0.31,0.755,0.38,0.20"),
         ("cover-bar", "nsfw/cover-bar", "bbox=0,0.78,1,0.22,fill=#ffffff"),
         ("x-4x5", "jp/square-1200", ""),
         ("booth", "jp/booth-header-1400x1000", "")]
for name, oid, params in picks:
    o = next(x for x in spec.OPS if x["id"] == oid)
    fn = ops.IMPL[o["impl"]]
    out = fn(src, params)
    ext = o["out"].split("/")[1]
    open(f"web/demo/{name}.{ext}", "wb").write(out)
    print("OUTPUT OK", name, len(out))
