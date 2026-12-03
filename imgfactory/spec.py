# 生成元スペック。app.py はここから route / llms.txt / openapi / skill.md を全部生成する。
# 1実装から直交軸で展開する。手書きルートは禁止。

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"  # Base USDC
BASE_URL = __import__("os").environ.get("PUBLIC_URL", "https://strike-expectations-obviously-phil.trycloudflare.com")
PAYTO = __import__("os").environ.get("PAYTO") or "0x84B838CA9Ccd390207c0D84a3fF75C45aCc1E96A"  # 受取ウォレット(Base)。PAYTO= で一時差し替え可（資金移動の燃料用）

# ---- 直交軸 ----
FORMATS = {
    "png": ("image/png", "lossless PNG"),
    "jpg": ("image/jpeg", "JPEG q90"),
    "webp": ("image/webp", "WebP q90, alpha kept"),
    "avif": ("image/avif", "AVIF crf28"),
}
RESIZE_W = [256, 512, 768, 1024, 1536, 2048]

OPS = []

def op(id, family, use_when, price, inp, out, impl, params="", note=""):
    OPS.append(dict(id=id, family=family, use_when=use_when, price=price,
                    inp=inp, out=out, impl=impl, params=params, note=note))

# ---- family: convert (4) ----
for k, (mime, d) in FORMATS.items():
    op(f"convert/to-{k}", "convert",
       f"Use when a tool or uploader rejects your file and you need {d} without opening an editor.",
       0.004, "image", mime, f"to_{k}")

# ---- family: resize (6 + fit + pad) ----
for w in RESIZE_W:
    op(f"resize/w{w}", "resize",
       f"Use when you need the long edge at {w}px (VRAM budget, CDN, dataset norm) with aspect preserved.",
       0.004, "image", "image/png", "resize", params=f"w={w}")
for w in (512, 1024):
    op(f"fit/w{w}", "resize",
       f"Use when the output must fit inside {w}x{w} without cropping (thumbnails, previews).",
       0.004, "image", "image/png", "fit", params=f"w={w}")
    op(f"pad/w{w}", "resize",
       f"Use when you need a square {w}x{w} canvas and no cropping (LoRA/bucket prep).",
       0.004, "image", "image/png", "pad", params=f"w={w}")

# ---- family: clean ----
op("clean/strip-exif", "clean",
   "Use when metadata leaks GPS/camera/software and you must ship a clean file.",
   0.003, "image", "image/jpeg", "strip_exif")
op("clean/flatten-alpha", "clean",
   "Use when a transparent PNG must become opaque on a chosen background (JPEG path).",
   0.003, "image", "image/jpeg", "flatten_alpha", params="bg=#ffffff")
op("clean/icc-to-srgb", "clean",
   "Use when colors shift after processing because of a non-sRGB ICC profile.",
   0.004, "image", "image/png", "icc_to_srgb")
op("clean/trim-border", "clean",
   "Use when a scan or screenshot has solid-color borders to remove before OCR or tiling.",
   0.005, "image", "image/png", "trim_border")
op("clean/rotate-auto", "clean",
   "Use when phone photos arrive sideways because of the EXIF orientation flag.",
   0.003, "image", "image/png", "rotate_auto")
op("clean/dpi-300", "clean",
   "Use when a printer or an uploader requires 300 DPI metadata.",
   0.002, "image", "image/png", "dpi_300")

# ---- family: analyze (no model) ----
op("analyze/dimensions", "analyze",
   "Use when you must know pixel size and aspect ratio before deciding a resize path.",
   0.002, "image", "application/json", "dimensions")
op("analyze/sha256", "analyze",
   "Use when de-duplicating a corpus by exact content hash.",
   0.002, "image", "application/json", "sha256")
op("analyze/phash", "analyze",
   "Use when de-duplicating near-identical images (resized/re-encoded copies).",
   0.006, "image", "application/json", "phash")
op("analyze/corrupt", "analyze",
   "Use when ingesting a large batch and you need to drop truncated files before GPU work.",
   0.002, "image", "application/json", "corrupt")
op("analyze/mono-ratio", "analyze",
   "Use when filtering line art / monochrome scans out of a photo dataset.",
   0.004, "image", "application/json", "mono_ratio")
op("analyze/blur", "analyze",
   "Use when culling soft or out-of-focus shots before captioning.",
   0.005, "image", "application/json", "blur")
op("analyze/palette", "analyze",
   "Use when you need dominant colors for theming or a caption.",
   0.004, "image", "application/json", "palette")
op("analyze/exif", "analyze",
   "Use when you need camera/exposure/software fields as structured JSON.",
   0.003, "image", "application/json", "exif")

# ---- family: watermark (3) ----
op("watermark/text", "watermark",
   "Use when you must stamp an ownership or preview notice in the corner before sharing a draft.",
   0.005, "image", "image/png", "watermark_text", params="text=PREVIEW")
op("watermark/tiled", "watermark",
   "Use when a single corner mark is too easy to crop and the whole image must carry a repeated notice.",
   0.006, "image", "image/png", "watermark_tiled", params="text=PREVIEW")
op("watermark/remove-white-border", "watermark",
   "Use when a render or export has white padding around it that must go before compositing or watermarking.",
   0.004, "image", "image/png", "remove_white_border")

# ---- family: geometry (7) ----
CROP_W = [256, 512, 1024]
for w in CROP_W:
    op(f"geometry/crop-center-{w}", "geometry",
       f"Use when you need an exact {w}x{w} center crop (dataset squares, avatars) and edges may be lost.",
       0.003, "image", "image/png", "crop_center", params=f"w={w}")
op("geometry/flip-h", "geometry",
   "Use when you need a left-right mirror image (augmentation, selfie un-mirroring).",
   0.002, "image", "image/png", "flip_h")
op("geometry/flip-v", "geometry",
   "Use when you need an upside-down mirror image (augmentation, scanner output fixed).",
   0.002, "image", "image/png", "flip_v")
op("geometry/sharpen", "geometry",
   "Use when a downscaled or slightly soft image needs crisper edges before publishing.",
   0.003, "image", "image/png", "sharpen")
op("geometry/posterize", "geometry",
   "Use when you want a flat, reduced-color poster look or smaller PNGs (4 bits per channel).",
   0.003, "image", "image/png", "posterize", params="bits=4")
op("geometry/grayscale", "geometry",
   "Use when color is irrelevant or harmful (OCR prep, line-art datasets, print proofs).",
   0.002, "image", "image/png", "grayscale")

# ---- family: batch (job) ----
op("jobs/submit", "jobs",
   "Use when you have more than ~20 files: submit once, poll, download a zip. 100 files per job.",
   0.02, "multipart+spec", "application/json", "job_submit")
op("jobs/status", "jobs",
   "Use when polling a submitted job by id.",
   0.001, "query", "application/json", "job_status")

# ---- family: adult / jp marketplace specs (the differentiator) ----
# 検索は description への語彙一致なので、EN と JP の両方を入れておく
# (mosaic/pixelate/censor/モザイク/修正/同人/doujin/BOOTH/入稿)。
op("nsfw/mosaic-full", "adult",
   "Use when a whole illustration, manga panel, doujin cover or AI girl must be pixelated/censored before posting: mosaic the entire frame at lvl=14. モザイク 修正 全画面.",
   0.05, "image", "image/jpeg", "mosaic_full", params="lvl=14")
op("nsfw/mosaic-box", "adult",
   "Use when only one region must be mosaicked (pixelate/censor one area for a preview or banner): pass bbox=x,y,w,h in pixels, or a=1 with fx,fy,fw,fh fractions. 部分モザイク 局部修正 同人 入稿.",
   0.06, "image", "image/jpeg", "mosaic_box", params="a=1,bbox=0.28,0.3,0.44,0.35,lvl=12")
op("nsfw/cover-bar", "adult",
   "Use when a region must be hidden by a solid bar instead of mosaic (same bbox forms as nsfw/mosaic-box): black bar censor for NSFW previews, 黒帯 隠す 修正.",
   0.04, "image", "image/jpeg", "cover_bar", params="a=1,bbox=0.2,0.3,0.6,0.3,fill=#000000")
op("jp/ogp-1200x630", "adult",
   "Use when you need a 1200x630 OGP/social card (X/Twitter card, note article header) from any aspect without letterboxing: center cover crop. OGP アイキャッチ 同人告知.",
   0.04, "image", "image/jpeg", "jp_ogp")
op("jp/booth-header-1400x1000", "adult",
   "Use when a BOOTH shop header must be exactly 1400x1000 WebP: BOOTH ショップ ヘッダー 同人 サークル 入稿 画像.",
   0.05, "image", "image/webp", "jp_booth_header")
op("jp/square-1200", "adult",
   "Use when a work needs a 1200x1200 square WebP cover for a marketplace grid (BOOTH/DLsite/メロンブックス風 正方形 サムネ 同人 表紙).",
   0.04, "image", "image/webp", "jp_square_1200")
op("jp/thumb-644x910", "adult",
   "Use when a store listing needs the 644x910 portrait thumbnail format as JPEG (同人 一覧 サムネ 縦長 入稿).",
   0.04, "image", "image/jpeg", "jp_thumb_644x910")



# ---- 検索語彙（buyer が打つ語を use_when の先頭に置く。index は slug 4点・name 2点・本文 1点で採点する）----
_USE = {
 "convert/to-png": "PNG convert: change any image to PNG, png converter, lossless, keep alpha, when an uploader wants PNG.",
 "convert/to-jpg": "JPG convert: change any image to JPEG, jpg converter, photo to jpg, when a form only takes JPG.",
 "convert/to-webp": "WebP convert: png to webp, jpg to webp, webp converter, smaller web images, alpha kept.",
 "convert/to-avif": "AVIF convert: convert to avif, avif encoder, next-gen compression, smallest files.",
 "resize/w256": "Resize image to 256px: shrink, downscale, small avatar, thumbnail size, long edge 256.",
 "resize/w512": "Resize image to 512px: shrink image, downscale, thumbnails, dataset norm, long edge 512.",
 "resize/w768": "Resize image to 768px: downscale image, shrink photo, CDN size, long edge 768.",
 "resize/w1024": "Resize image to 1024px: scale down image, shrink, preview size, long edge 1024.",
 "resize/w1536": "Resize image to 1536px: downscale image, shrink, web hero size, long edge 1536.",
 "resize/w2048": "Resize image to 2048px: downscale image, shrink, print-lite size, long edge 2048.",
 "fit/w512": "Fit image inside 512x512: image size fit, contain without crop, thumbnail generator, banner preview.",
 "fit/w1024": "Fit image inside 1024x1024: contain, image size fit, no crop, preview.",
 "pad/w512": "Pad image to square 512x512: pad to square, letterbox image, aspect ratio fix, LoRA bucket prep.",
 "pad/w1024": "Pad image to square 1024x1024: pad to square, letterbox image, aspect ratio fix, dataset prep.",
 "clean/strip-exif": "Strip EXIF: remove exif, remove metadata, strip metadata, gps from photo, exif remover, ship a clean file.",
 "clean/flatten-alpha": "Flatten alpha to JPEG: transparent background to white, flatten png, alpha channel removal, opaque on color.",
 "clean/icc-to-srgb": "ICC profile fix: icc to srgb, srgb conversion, colors shift after processing, profile mismatch.",
 "clean/trim-border": "Trim border: remove border, trim whitespace, remove white border, solid-color frame removal before OCR.",
 "clean/rotate-auto": "Rotate photo: auto orient, fix sideways photo, orientation fix, exif orientation, rotate image upright.",
 "clean/dpi-300": "Set 300 DPI metadata: dpi fix, print dpi, 300 dpi tag for printers and uploaders.",
 "analyze/dimensions": "Image dimensions: image size, width and height, aspect ratio, resolution check, image info.",
 "analyze/sha256": "Image sha256 hash: file hash, checksum, content address, dedupe key.",
 "analyze/phash": "Perceptual hash: phash, image hash, image dedupe, duplicate photos, near-duplicate detection.",
 "analyze/corrupt": "Corrupt image check: is the file broken, truncated image, decode test, validate upload.",
 "analyze/mono-ratio": "Mono ratio: grayscale share, black and white amount, scan detection.",
 "analyze/blur": "Blur detection: blurry photo, image sharpness, focus score, motion blur, is it blurry.",
 "analyze/palette": "Color palette: dominant color, dominant colors, color extraction, palette generator, k-means colors.",
 "analyze/exif": "EXIF viewer: read exif, camera model, gps from photo, exif dump, metadata viewer, exif strip check.",
 "watermark/text": "Watermark text: add text watermark, copyright stamp, overlay text on image.",
 "watermark/tiled": "Tiled watermark: repeat watermark, diagonal tiled stamp, preview protection.",
 "watermark/remove-white-border": "Remove white border: trim scanner white, border removal, cleanup before OCR.",
 "geometry/crop-center-256": "Crop image center 256x256: center crop, square crop, thumbnail crop.",
 "geometry/crop-center-512": "Crop image center 512x512: center crop, square crop, avatar crop.",
 "geometry/crop-center-1024": "Crop image center 1024x1024: center crop, square crop, preview crop.",
 "geometry/flip-h": "Flip image horizontally: mirror image, flip h, left-right mirror.",
 "geometry/flip-v": "Flip image vertically: mirror image, flip v, upside down.",
 "geometry/sharpen": "Sharpen image: unsharp mask, add detail, sharpen photo, crisp edges.",
 "geometry/posterize": "Posterize image: reduce colors, flat art look, 4-level posterize.",
 "geometry/grayscale": "Grayscale image: convert to black and white, desaturate, grayscale photo.",
 "jobs/submit": "Batch job: run one op over many files, batch resize, zip results, bulk image work.",
 "jobs/status": "Batch job status: poll job progress, fetch finished zip.",
 "nsfw/mosaic-full": "Mosaic censor full: pixelate image, mosaic whole image, censor pixelate, NSFW blur all.",
 "nsfw/mosaic-box": "Mosaic box censor: mosaic a region, bbox censor, pixelate area, NSFW mosaic box.",
 "nsfw/cover-bar": "Cover bar censor: black bar over a region, cover text, bar censor, NSFW cover.",
 "jp/ogp-1200x630": "Japanese OGP image: 1200x630 ogp, x card image, jp social preview, cover crop.",
 "jp/booth-header-1400x1000": "BOOTH header 1400x1000: jp store header, booth shop header, webp cover crop.",
 "jp/square-1200": "Square 1200x1200 webp: jp square post, instagram square, cover crop.",
 "jp/thumb-644x910": "Portrait thumbnail 644x910 jpeg: 同人 一覧 サムネ 縦長, jp listing thumb.",
}
for _o in OPS:
    if _o["id"] in _USE:
        _o["use_when"] = _USE[_o["id"]]
for _o in OPS:
    if not _o["use_when"].startswith("Use when"):
        _o["use_when"] = "Use when " + _o["use_when"]

# ---- 空白語の route（索引で 0 件だった語を名乗る）----
op("thumbs/contact-sheet", "thumbs", "Contact sheet: contact sheet generator, thumbnail grid, filmstrip overview of one image, 3x3 grid.", 0.005, "image", "image/jpeg", "contact_sheet")
op("thumbs/thumbnail", "thumbs", "Thumbnail generator: generate thumbnail, make a thumb, small preview jpeg, 256px thumb.", 0.004, "image", "image/jpeg", "thumb")
op("filter/pixelate", "filter", "Pixelate image: pixelate, pixel art downscale, blocky censor, 8-bit look.", 0.005, "image", "image/jpeg", "mosaic_full", params="lvl=12")
op("clean/fix-orientation", "clean", "Fix sideways photo: rotate photo upright, auto orient, orientation fix alias.", 0.004, "image", "image/png", "rotate_auto")

op("resize/resize-image", "resize", "Resize image: scale an image, downscale to 1024px long edge, image resizer.", 0.004, "image", "image/png", "resize", params="w=1024")
op("clean/remove-metadata", "clean", "Remove metadata: strip all EXIF and metadata, metadata remover, clean photo.", 0.004, "image", "image/jpeg", "strip_exif")
op("analyze/image-dimensions", "analyze", "Image dimensions: width height and aspect ratio of an image, image size reader.", 0.004, "image", "application/json", "dimensions")
op("analyze/duplicate-photos", "analyze", "Duplicate photos: perceptual hash to find duplicate images, near-duplicate detector, image dedupe.", 0.004, "image", "application/json", "phash")
op("analyze/dominant-color", "analyze", "Dominant color: extract dominant colors from an image, color palette k-means, hex colors.", 0.004, "image", "application/json", "palette")
op("convert/image-to-webp", "convert", "Image to WebP: convert image to webp, png to webp, jpg to webp, smaller web images.", 0.004, "image", "image/webp", "to_webp")
op("pad/pad-to-square", "pad", "Pad to square: letterbox an image to a square canvas without cropping.", 0.004, "image", "image/png", "pad", params="w=1024")
op("thumbs/thumbnail-generator", "thumbs", "Thumbnail generator: generate a thumbnail, make small preview jpeg.", 0.004, "image", "image/jpeg", "thumb")

# ---- 長尾・買い手語の alias（人手で打つ語）----
op("thumbs/og-image", "thumbs", "OG image: open graph image 1200x630, social card image, twitter card preview png.", 0.005, "image", "image/png", "crop_center", params="w=1200,h=630")
op("thumbs/youtube-thumbnail", "thumbs", "YouTube thumbnail: 1280x720 thumbnail for youtube, video thumbnail png.", 0.005, "image", "image/png", "crop_center", params="w=1280,h=720")
op("thumbs/avatar", "thumbs", "Avatar maker: square avatar crop 400x400, profile picture, round-ready png.", 0.004, "image", "image/png", "crop_center", params="w=400,h=400")
op("thumbs/wordpress-thumbnail", "thumbs", "WordPress thumbnail: 300px post thumbnail png for wordpress media, featured image size.", 0.004, "image", "image/png", "resize", params="w=300")
op("convert/favicon", "convert", "Favicon maker: 64x64 png favicon from an image, site icon, apple touch icon base.", 0.004, "image", "image/png", "fit", params="w=64")
op("convert/screenshot-compress", "convert", "Compress screenshot: shrink a screenshot to webp, lossless-ish size cut, lighter uploads.", 0.004, "image", "image/webp", "to_webp")
op("thumbs/product-photo", "thumbs", "Product photo thumbnail: square 800x800 catalog image crop for shops, listing photo.", 0.005, "image", "image/png", "crop_center", params="w=800,h=800")
op("clean/remove-background-white", "clean", "White background flatten: composite transparent image on white, flatten alpha to white for marketplaces.", 0.004, "image", "image/jpeg", "flatten_alpha")

op("convert/heic-to-jpg", "convert", "HEIC to JPG: convert iPhone HEIC/HEIF photo to jpeg for web upload, heic converter.", 0.005, "image", "image/jpeg", "heic_to_jpg")
op("clean/crop-box", "clean", "Crop to box: crop an image to exact pixel box l,t,w,h, manual crop.", 0.004, "image", "image/png", "crop_box", params="l=0,t=0,w=256,h=256")
op("clean/rotate90", "clean", "Rotate 90 degrees clockwise: rotate image 90, turn photo sideways.", 0.004, "image", "image/png", "rotate90")
op("clean/rotate180", "clean", "Rotate 180 degrees: flip image upside down, rotate half turn.", 0.004, "image", "image/png", "rotate180")
op("clean/rotate270", "clean", "Rotate 270 degrees: rotate image 90 counterclockwise, turn photo left.", 0.004, "image", "image/png", "rotate270")

op("analyze/qr-scan", "analyze", "QR code scan: decode QR codes and barcodes from an image, read qr, barcode reader.", 0.004, "image", "application/json", "qr_scan")
op("analyze/main-image", "analyze", "Main image detect: extract og:image and twitter:image main photo URL from a page, page preview image.", 0.004, "image", "application/json", "main_image")

op("convert/image-to-pdf", "convert", "Image to PDF: turn a jpg or png into a single-page PDF, image to pdf converter.", 0.006, "image", "application/pdf", "to_pdf")
op("convert/pdf-to-png", "convert", "PDF to PNG: render page 1 of a PDF as a png image, pdf page preview, pdf thumbnail.", 0.006, "image", "image/png", "pdf_to_png", params="dpi=150")
op("geometry/rounded-corners", "geometry", "Rounded corners: round the corners of an image, radius r, app icon shape, transparent png.", 0.005, "image", "image/png", "rounded", params="r=32")
op("geometry/add-border", "geometry", "Add border: add a solid frame around an image, white border w px, photo frame.", 0.005, "image", "image/png", "add_border", params="w=8")

CREDIT_PACKS_USDC = {"5": 5.0, "20": 20.0, "50": 50.0}

# Repricing: the crowded sub-cent band converts worst; single ops sit at 1-6c,
# dedicated adult/jp ops higher, and the batch job is priced as a job.
_REPRICE = {"analyze/": 0.004, "clean/": 0.004, "convert/": 0.005, "resize/": 0.005,
            "fit/": 0.005, "pad/": 0.005, "geometry/": 0.005, "watermark/": 0.01,
            "thumbs/": 0.005, "filter/": 0.005, "nsfw/": 0.02, "jp/": 0.02}
for _o in OPS:
    for _k, _v in _REPRICE.items():
        if _o["id"].startswith(_k):
            _o["price"] = _v
for _o in OPS:
    if _o["id"] == "jobs/submit":
        _o["price"] = 0.10

