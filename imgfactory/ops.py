import io, hashlib, re, subprocess, tempfile, os, json
from PIL import Image, ImageOps, ImageFilter, ImageStat

try:
    import pillow_heif as _ph; _ph.register_heif_opener()
except Exception:
    pass

def _open(b):
    im = Image.open(io.BytesIO(b))
    im.load()
    return im

def _save(im, fmt):
    o = io.BytesIO()
    if fmt == "jpg" or fmt == "jpeg":
        im.convert("RGB").save(o, "JPEG", quality=90, optimize=True)
    elif fmt == "png":
        im.save(o, "PNG", optimize=True)
    elif fmt == "webp":
        im.save(o, "WEBP", quality=90)
    elif fmt == "avif":
        im.save(o, "AVIF", quality=72)
    else:
        raise ValueError(fmt)
    return o.getvalue()

def to_png(b, p):  return _save(_open(b), "png")
def to_jpg(b, p):  return _save(_open(b), "jpg")
def to_webp(b, p): return _save(_open(b), "webp")
def to_avif(b, p): return _save(_open(b), "avif")

def _w(p):
    for kv in p.split(","):
        if kv.startswith("w="): return int(kv[2:])
    raise ValueError("w")

def resize(b, p):
    im = _open(b); w = _w(p)
    if im.width <= w: return _save(im, "png")
    h = round(im.height * w / im.width)
    return _save(im.resize((w, h), Image.LANCZOS), "png")

def fit(b, p):
    im = _open(b); w = _w(p)
    im.thumbnail((w, w), Image.LANCZOS)
    return _save(im, "png")

def pad(b, p):
    im = _open(b); w = _w(p)
    im.thumbnail((w, w), Image.LANCZOS)
    c = Image.new("RGB", (w, w), (255, 255, 255))
    c.paste(im.convert("RGB"), ((w - im.width) // 2, (w - im.height) // 2))
    return _save(c, "png")

def strip_exif(b, p):
    im = _open(b)
    d = Image.new(im.mode, im.size); d.putdata(list(im.getdata()))
    return _save(d, "jpg")

def flatten_alpha(b, p):
    im = _open(b).convert("RGBA")
    bg = Image.new("RGB", im.size, (255, 255, 255)); bg.paste(im, mask=im.split()[-1])
    return _save(bg, "jpg")

def icc_to_srgb(b, p):
    im = _open(b)
    if im.mode not in ("RGB", "RGBA"): im = im.convert("RGBA")
    try:
        from PIL import ImageCms
        src = ImageCms.ImageCmsProfile(io.BytesIO(im.info["icc_profile"]))
        im = ImageCms.profileToProfile(im, src, ImageCms.createProfile("sRGB"), outputMode="RGBA")
    except Exception:
        pass
    return _save(im, "png")

def trim_border(b, p):
    from PIL import ImageChops
    im = _open(b).convert("RGB")
    bg = Image.new("RGB", im.size, im.getpixel((0, 0)))
    diff = ImageChops.difference(im, bg)
    box = diff.convert("L").point(lambda x: 255 if x > 12 else 0).getbbox()
    return _save(im.crop(box) if box else im, "png")

def rotate_auto(b, p):  return _save(ImageOps.exif_transpose(_open(b)), "png")

def dpi_300(b, p):
    o = io.BytesIO(); _open(b).save(o, "PNG", dpi=(300, 300)); return o.getvalue()

def dimensions(b, p):
    im = _open(b)
    return json.dumps({"width": im.width, "height": im.height,
                       "aspect": round(im.width / im.height, 4), "mode": im.mode}).encode()

def sha256(b, p):  return json.dumps({"sha256": hashlib.sha256(b).hexdigest()}).encode()

def phash(b, p):
    im = ImageOps.grayscale(_open(b)).resize((16, 16), Image.LANCZOS)
    px = list(im.getdata()); avg = sum(px) / len(px)
    bits = "".join("1" if v > avg else "0" for v in px)
    return json.dumps({"phash": f"{int(bits, 2):064x}"}).encode()

def corrupt(b, p):
    try:
        _open(b); return json.dumps({"valid": True}).encode()
    except Exception as e:
        return json.dumps({"valid": False, "error": str(e)[:120]}).encode()

def mono_ratio(b, p):
    im = ImageOps.grayscale(_open(b)).resize((128, 128))
    px = list(im.getdata())
    near = sum(1 for a, c in zip(px, px[1:]) if abs(a - c) < 3)
    return json.dumps({"mono_ratio": round(near / max(len(px) - 1, 1), 3)}).encode()

def blur(b, p):
    im = ImageOps.grayscale(_open(b)).resize((256, 256)).filter(ImageFilter.FIND_EDGES)
    v = ImageStat.Stat(im).var[0]
    return json.dumps({"edge_var": round(v, 2), "soft": v < 800}).encode()

def palette(b, p):
    im = _open(b).convert("RGB").resize((96, 96))
    q = im.quantize(colors=6, method=Image.MEDIANCUT).convert("RGB")
    from collections import Counter
    c = Counter(q.getdata()).most_common(6)
    return json.dumps({"palette": ["#%02x%02x%02x" % k for k, _ in c]}).encode()

def exif(b, p):
    im = _open(b)
    d = {k: str(v)[:80] for k, v in (im.getexif() or {}).items()}
    return json.dumps({"exif": d, "icc": bool(im.info.get("icc_profile"))}).encode()

# ---- watermark ----
def _param(p, key, default):
    for kv in p.split(","):
        if kv.startswith(key + "="): return kv[len(key) + 1:]
    return default

def _font(size):
    from PIL import ImageFont
    return ImageFont.load_default(size=max(int(size), 10))

def watermark_text(b, p):
    from PIL import ImageDraw
    im = _open(b).convert("RGBA")
    text = _param(p, "text", "PREVIEW")
    font = _font(min(im.size) / 12)
    layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    l, t, r, btm = d.textbbox((0, 0), text, font=font, stroke_width=2)
    m = max(min(im.size) // 40, 4)
    xy = (im.width - (r - l) - m - l, im.height - (btm - t) - m - t)
    d.text(xy, text, font=font, fill=(255, 255, 255, 150), stroke_width=2, stroke_fill=(0, 0, 0, 110))
    return _save(Image.alpha_composite(im, layer), "png")

def watermark_tiled(b, p):
    from PIL import ImageDraw
    im = _open(b).convert("RGBA")
    text = _param(p, "text", "PREVIEW")
    font = _font(min(im.size) / 16)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    l, t, r, btm = probe.textbbox((0, 0), text, font=font)
    tw, th = r - l, btm - t
    # draw a rotated tile grid on an oversized canvas, then center-crop to the image
    side = int((im.width ** 2 + im.height ** 2) ** 0.5) + 1
    layer = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    sx, sy = tw + max(tw // 2, 20), th * 4
    for row, y in enumerate(range(-th, side, sy)):
        off = (sx // 2) * (row % 2)
        for x in range(-tw - off, side, sx):
            d.text((x - l, y - t), text, font=font, fill=(255, 255, 255, 80))
    layer = layer.rotate(30, resample=Image.BICUBIC)
    ox, oy = (side - im.width) // 2, (side - im.height) // 2
    layer = layer.crop((ox, oy, ox + im.width, oy + im.height))
    return _save(Image.alpha_composite(im, layer), "png")

def remove_white_border(b, p):
    im = _open(b)
    rgb = im.convert("RGB")
    # pixels darker than near-white (any channel < 245) count as content
    mask = rgb.point(lambda v: 255 if v < 245 else 0).convert("L").point(lambda v: 255 if v else 0)
    box = mask.getbbox()
    return _save(im.crop(box) if box else im, "png")

# ---- geometry ----
def crop_center(b, p):
    im = _open(b); w = _w(p)
    h = w
    for kv in p.split(","):
        if kv.startswith("h="): h = int(kv[2:])
    ar = w / h
    if im.width / im.height > ar:
        nh = im.height; nw = round(nh * ar)
    else:
        nw = im.width; nh = round(nw / ar)
    l, t = (im.width - nw) // 2, (im.height - nh) // 2
    c = im.crop((l, t, l + nw, t + nh))
    return _save(c.resize((w, h), Image.LANCZOS) if (c.width != w or c.height != h) else c, "png")

def crop_box(b, p):
    kv = dict(x.split("=", 1) for x in p.split(",") if "=" in x)
    im = _open(b)
    l, t = int(kv["l"]), int(kv["t"]); w, h = int(kv["w"]), int(kv["h"])
    return _save(im.crop((l, t, l + w, t + h)), "png")

def rotate90(b, p):  return _save(_open(b).rotate(-90, expand=True), "png")
def rotate180(b, p): return _save(_open(b).rotate(180, expand=True), "png")
def rotate270(b, p): return _save(_open(b).rotate(90, expand=True), "png")

def heic_to_jpg(b, p):
    try:
        import pillow_heif; pillow_heif.register_heif_opener()
    except Exception:
        pass
    return _save(_open(b).convert("RGB"), "jpg")

def qr_scan(b, p):
    import zxingcpp
    im = _open(b)
    res = zxingcpp.read_barcodes(im)
    out = [{"text": r.text, "format": str(r.format).split(".")[-1],
            "x": r.position.top_left.x, "y": r.position.top_left.y} for r in res]
    return json.dumps({"count": len(out), "codes": out}).encode()

def main_image(b, p):
    html = b[:400000].decode("utf-8", "ignore")
    found = []
    for m in re.finditer(r'<meta[^>]+(?:property|name)=["\'](og:image(?::secure_url)?|twitter:image)["\'][^>]*>', html, re.I):
        tag = m.group(0)
        c = re.search(r'content=["\']([^"\']+)["\']', tag, re.I)
        if c: found.append({"rel": m.group(1).lower(), "url": c.group(1)})
    return json.dumps({"count": len({f["url"] for f in found}), "images": found}).encode()

def rounded(b, p):
    r = 32
    for kv in p.split(","):
        if kv.startswith("r="): r = int(kv[2:])
    im = _open(b).convert("RGBA")
    from PIL import ImageDraw
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius=r, fill=255)
    im.putalpha(mask)
    return _save(im, "png")

def add_border(b, p):
    w = 8
    col = "#ffffff"
    for kv in p.split(","):
        if kv.startswith("w="): w = int(kv[2:])
        elif kv.startswith("c="): col = "#" + kv[2:].lstrip("#")
    im = _open(b).convert("RGB")
    from PIL import ImageOps as _O
    return _save(_O.expand(im, border=w, fill=col), "png")

def to_pdf(b, p):
    im = _open(b).convert("RGB")
    buf = io.BytesIO(); im.save(buf, "PDF", resolution=150.0); return buf.getvalue()

def pdf_to_png(b, p):
    d = 150
    for kv in p.split(","):
        if kv.startswith("dpi="): d = int(kv[4:])
    if b[:5] != b"%PDF-":
        return _save(_open(b), "png")
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(b)
    page = pdf[0]
    im = page.render(scale=d / 72).to_pil()
    return _save(im, "png")

def flip_h(b, p):  return _save(ImageOps.mirror(_open(b)), "png")
def flip_v(b, p):  return _save(ImageOps.flip(_open(b)), "png")

def sharpen(b, p):
    im = _open(b)
    if im.mode not in ("RGB", "RGBA", "L"): im = im.convert("RGBA")
    return _save(im.filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=3)), "png")

def posterize(b, p):
    im = _open(b)
    bits = int(_param(p, "bits", "4"))
    if im.mode == "RGBA":
        r, g, bl, a = im.split()
        out = ImageOps.posterize(Image.merge("RGB", (r, g, bl)), bits).convert("RGBA")
        out.putalpha(a)
    else:
        out = ImageOps.posterize(im.convert("RGB") if im.mode != "L" else im, bits)
    return _save(out, "png")

def grayscale(b, p):
    im = _open(b)
    return _save(im.convert("LA") if "A" in im.getbands() else im.convert("L"), "png")

def ffmpeg_convert(b, target):
    with tempfile.TemporaryDirectory() as t:
        i = os.path.join(t, "i"); o = os.path.join(t, "o." + target)
        open(i, "wb").write(b)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", i, o], check=True)
        return open(o, "rb").read()

# ---- adult / marketplace family ----
def _box(p, im):
    """bbox takes 4 numbers, comma-separated: pixels, or 0-1 fractions when a=1.
    Commas inside bbox mean the value runs until the next key=token."""
    toks = p.split(",")
    v = []
    for i, t in enumerate(toks):
        if t.startswith("bbox="):
            v.append(t[5:])
            for u in toks[i + 1:]:
                if "=" in u: break
                v.append(u)
            break
    if len(v) != 4: raise ValueError("bbox needs 4 numbers: x,y,w,h")
    v = [float(x) for x in v]
    if _param(p, "a", "1") == "1":
        v = [v[0] * im.width, v[1] * im.height, v[2] * im.width, v[3] * im.height]
    x, y, w, h = (int(round(z)) for z in v)
    return max(0, x), max(0, y), min(im.width, x + w), min(im.height, y + h)

def _pix(im, lvl):
    lvl = max(2, lvl)
    small = im.resize((max(1, im.width // lvl), max(1, im.height // lvl)), Image.BOX)
    return small.resize(im.size, Image.NEAREST)

def mosaic_full(b, p):
    im = _open(b).convert("RGB")
    return _save(_pix(im, int(_param(p, "lvl", "14"))), "jpg")

def mosaic_box(b, p):
    im = _open(b).convert("RGB")
    box = _box(p, im)
    if box[2] > box[0] and box[3] > box[1]:
        im.paste(_pix(im.crop(box), int(_param(p, "lvl", "12"))), box[:2])
    return _save(im, "jpg")

def cover_bar(b, p):
    from PIL import ImageDraw
    im = _open(b).convert("RGB")
    box = _box(p, im)
    ImageDraw.Draw(im).rectangle(box, fill=_param(p, "fill", "#000000"))
    return _save(im, "jpg")

def _cover(im, w, h):
    s = max(w / im.width, h / im.height)
    im = im.convert("RGB").resize((max(w, round(im.width * s)), max(h, round(im.height * s))), Image.LANCZOS)
    l, t = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((l, t, l + w, t + h))

def jp_ogp(b, p):        return _save(_cover(_open(b), 1200, 630), "jpg")
def jp_booth_header(b, p): return _save(_cover(_open(b), 1400, 1000), "webp")
def jp_square_1200(b, p):  return _save(_cover(_open(b), 1200, 1200), "webp")
def jp_thumb_644x910(b, p): return _save(_cover(_open(b), 644, 910), "jpg")

def thumb(b, p):
    """256px thumb, jpeg q80."""
    im = _open(b).convert("RGB")
    im.thumbnail((int(_param(p, "w", "256")),) * 2, Image.LANCZOS)
    o = io.BytesIO(); im.save(o, "JPEG", quality=80, optimize=True)
    return o.getvalue()

def contact_sheet(b, p):
    """3x3 grid of the same image at 200px cells (filmstrip overview)."""
    im = _open(b).convert("RGB")
    cell = int(_param(p, "cell", "200"))
    cols = int(_param(p, "cols", "3")); rows = int(_param(p, "rows", "3"))
    src = im.copy(); src.thumbnail((cell, cell), Image.LANCZOS)
    sheet = Image.new("RGB", (cols * cell, rows * cell), (24, 24, 24))
    for r in range(rows):
        for c in range(cols):
            sheet.paste(src, (c * cell + (cell - src.width) // 2, r * cell + (cell - src.height) // 2))
    o = io.BytesIO(); sheet.save(o, "JPEG", quality=88, optimize=True)
    return o.getvalue()

IMPL = {k: v for k, v in list(globals().items()) if callable(v) and not k.startswith("_")}

IMPL.update({f"to_{f}": (lambda f: lambda b, p: _save(_open(b), f))(f) for f in ("png", "jpg", "webp", "avif")})
