"""Images: download, fit to 4:5, and draw Thai text cards with a real browser (Chromium)."""
import base64
import io
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests
from PIL import Image, ImageFilter, ImageOps

from . import config, util

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
PLAYWRIGHT_PIN = "playwright==1.63.0"


class MediaError(Exception):
    pass


def open_image(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise MediaError("ไฟล์นี้ไม่ใช่ภาพ หรือภาพเสีย") from None
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (0, 0, 0))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    return img.convert("RGB")


def download(url: str) -> bytes:
    """photo_url images. 'repo:path' reads a file kept in this repo (used by the examples)."""
    if url.startswith("repo:"):
        path = (config.ROOT / url[5:]).resolve()
        if config.ROOT.resolve() not in path.parents or not path.exists():
            raise MediaError(f"ไม่มีไฟล์ {url[5:]} ใน repo")
        data = path.read_bytes()
    else:
        data = _fetch(url)
    open_image(data)  # make sure it really is an image
    return data


POSITIONS = {"บนซ้าย": (0.25, 0.25), "ซ้ายบน": (0.25, 0.25), "บนขวา": (0.75, 0.25), "ขวาบน": (0.75, 0.25),
             "ล่างซ้าย": (0.25, 0.75), "ซ้ายล่าง": (0.25, 0.75), "ล่างขวา": (0.75, 0.75), "ขวาล่าง": (0.75, 0.75),
             "บน": (0.5, 0.25), "ล่าง": (0.5, 0.75), "ซ้าย": (0.25, 0.5), "ขวา": (0.75, 0.5), "กลาง": (0.5, 0.5)}


def parse_zoom(text: str):
    """Owner's caption on a photo, e.g. "ซูม ล่างขวา", "ซูมกลาง 3 เท่า" → {"x","y","zoom"} or None."""
    t = (text or "").replace(" ", "").lower()
    if t.startswith("ไม่ซูม") or t.startswith("ภาพเต็ม"):
        return {"x": 0.5, "y": 0.5, "zoom": 1.0}
    if not (t.startswith("ซูม") or t.startswith("zoom")):
        return None
    t = t[3:] if t.startswith("ซูม") else t[4:]
    m = re.search(r"(\d+(?:\.\d+)?)(?:เท่า|x)?", t)
    z = min(max(float(m.group(1)), 1.2), 6) if m else 2.0
    for word in sorted(POSITIONS, key=len, reverse=True):
        if word in t:
            x, y = POSITIONS[word]
            return {"x": x, "y": y, "zoom": z}
    return {"x": 0.5, "y": 0.5, "zoom": z}


def zoom(data: bytes, focus: dict) -> bytes:
    """Cut a 4:5 window around one point (x, y as 0-1 of the photo), `zoom` times closer than the widest 4:5 cut."""
    img = open_image(data)
    W, H = img.size
    ar = config.CARD_W / config.CARD_H
    bw, bh = (H * ar, H) if W / H > ar else (W, W / ar)
    z = max(0.5, float(focus.get("zoom", 2)))
    cw, ch = bw / z, bh / z
    cx, cy = float(focus["x"]) * W, float(focus["y"]) * H
    if z >= 1:  # stay inside the photo; below 1 the window is bigger than the photo and the rest is black
        cx = min(max(cx, cw / 2), W - cw / 2)
        cy = min(max(cy, ch / 2), H - ch / 2)
    box = tuple(int(round(v)) for v in (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2))
    out = img.convert("RGB").crop(box)
    if out.height < config.CARD_H:
        out = out.resize((config.CARD_W, config.CARD_H), Image.LANCZOS)
    buf = io.BytesIO()
    out.convert("RGB").save(buf, "JPEG", quality=95)
    return buf.getvalue()


def fit(data: bytes, how: str) -> Image.Image:
    """Make a 1080x1350 (4:5) image. crop = fill and cut edges; pad = whole image on a blurred copy;
    original = keep the image as it is."""
    img = open_image(data)
    W, H = config.CARD_W, config.CARD_H
    if how == "original":  # keep the shape (infographics with text near the edges)
        img.thumbnail((2048, 2048), Image.LANCZOS)
        return img
    if how == "crop":
        return ImageOps.fit(img, (W, H), Image.LANCZOS, centering=(0.5, 0.5))
    bg = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), 0.35)
    fg = ImageOps.contain(img, (W, H), Image.LANCZOS)
    bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
    return bg


def cover_9x16(data: bytes) -> bytes:
    """The owner's own clip cover, as a 1080x1920 JPEG: cropped to 9:16 when close, else padded on a blurred copy."""
    img = open_image(data)
    W, H = 1080, 1920
    if abs(img.width / img.height - W / H) < 0.08:
        return to_jpeg(ImageOps.fit(img, (W, H), Image.LANCZOS))
    bg = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    img.thumbnail((W, H), Image.LANCZOS)
    bg.paste(img, ((W - img.width) // 2, (H - img.height) // 2))
    return to_jpeg(bg)


def to_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92, optimize=True)
    return buf.getvalue()


def prepare(data: bytes, template: str, card: dict, how: str) -> bytes:
    """Final JPEG for Facebook: plain fitted photo, or the photo inside a text card."""
    if template == "none":
        return to_jpeg(fit(data, how))
    return render_card(template, data, card)


# ---------------- text cards ----------------

def _font_css() -> str:
    faces = []
    for weight, name in ((400, "Regular"), (500, "Medium"), (600, "SemiBold"), (700, "Bold")):
        f = config.FONTS_DIR / f"Kanit-{name}.ttf"
        b64 = base64.b64encode(f.read_bytes()).decode()
        faces.append(f"@font-face{{font-family:'Kanit';font-weight:{weight};"
                     f"src:url(data:font/ttf;base64,{b64}) format('truetype');}}")
    return "".join(faces)


def _marked(text: str, highlight: list[str]) -> str:
    """Escape text and colour the highlight words."""
    out = util.esc(text)
    for word in sorted({util.esc(w) for w in highlight if w}, key=len, reverse=True):
        out = out.replace(word, f"\u0001{word}\u0002")
    return out.replace("\u0001", '<span class="hl">').replace("\u0002", "</span>")


def _parts(card: dict) -> dict:
    hl = card.get("highlight") or []
    return {
        "lines": [_marked(t, hl) for t in card.get("lines") or []],
        "label": util.esc(card.get("label") or ""),
        "corner": util.esc(card.get("corner") or ""),
        "footer": util.esc(card.get("footer") or ""),
    }


GRAIN = ("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'>"
         "<filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2' stitchTiles='stitch'/>"
         "<feColorMatrix type='saturate' values='0'/></filter><rect width='100%' height='100%' filter='url(%23n)'/></svg>")

BASE_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1080px;height:1350px;overflow:hidden;background:#000}
body{font-family:'Kanit',sans-serif;position:relative;-webkit-font-smoothing:antialiased}
.fit{white-space:nowrap;display:block}
.hl{color:#FFC24A}
.corner{position:absolute;top:34px;right:36px;padding:6px 18px 8px;border-radius:999px;background:rgba(0,0,0,.6);
  color:#fff;font-weight:500;font-size:26px;line-height:1.3;border:1px solid rgba(255,255,255,.35);z-index:9}
"""


def _news_html(img: str, c: dict) -> str:
    """Sleeper Beat news: red news label + big Thai headline on dark, real photo below."""
    lines = "".join(f'<div class="fit line">{t}</div>' for t in c["lines"])
    label = f'<div class="label">{c["label"]}</div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
body{{background:#0B1220}}
.glow{{position:absolute;inset:0;background:
 radial-gradient(900px 600px at 0% 0%,rgba(0,170,160,.22),transparent 60%),
 radial-gradient(800px 600px at 100% 100%,rgba(255,170,60,.16),transparent 60%)}}
.head{{position:absolute;left:0;right:0;top:0;height:560px;display:flex;flex-direction:column;justify-content:center;
 padding:40px 64px 30px}}
.label{{align-self:flex-start;background:#D92D2D;color:#fff;font-weight:600;font-size:34px;line-height:1.35;
 padding:6px 22px 8px;border-radius:10px;margin-bottom:22px}}
.line{{color:#fff;font-weight:700;font-size:76px;line-height:1.3;text-shadow:0 3px 14px rgba(0,0,0,.45)}}
.photo{{position:absolute;left:0;right:0;bottom:0;height:790px;overflow:hidden}}
.photo img{{width:100%;height:100%;object-fit:cover;display:block}}
.photo .corner{{top:24px}}
.foot{{position:absolute;left:0;right:0;bottom:0;padding:40px 36px 18px;text-align:right;color:#E6E9EF;font-size:24px;
 background:linear-gradient(to top,rgba(0,0,0,.75),rgba(0,0,0,0))}}
</style><div class="glow"></div><div class="head">{label}{lines}</div>
<div class="photo"><img src="{img}">{corner}{foot}</div>"""


def _space_html(img: str, c: dict) -> str:
    """Sleeper Beat space/science fact card: full-bleed image, headline at the bottom."""
    lines = "".join(f'<div class="fit line">{t}</div>' for t in c["lines"])
    label = f'<div class="label">{c["label"]}</div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
.bg{{position:absolute;inset:0;width:1080px;height:1350px;object-fit:cover}}
.shade{{position:absolute;inset:0;background:linear-gradient(to top,rgba(0,0,0,.95) 0%,rgba(0,0,0,.84) 24%,
 rgba(0,0,0,.4) 44%,rgba(0,0,0,0) 60%)}}
.text{{position:absolute;left:64px;right:64px;bottom:110px}}
.label{{display:inline-block;background:rgba(0,150,140,.92);color:#fff;font-weight:600;font-size:30px;line-height:1.35;
 padding:5px 20px 7px;border-radius:10px;margin-bottom:18px}}
.line{{color:#fff;font-weight:700;font-size:74px;line-height:1.3;text-shadow:0 3px 16px rgba(0,0,0,.6)}}
.foot{{position:absolute;right:40px;bottom:38px;max-width:1000px;color:#C9CED8;font-size:24px;text-align:right}}
</style><img class="bg" src="{img}"><div class="shade"></div>{corner}
<div class="text">{label}{lines}</div>{foot}"""


def _space_full_html(img: str, c: dict) -> str:
    """Sleeper Beat full-bleed photo card (owner's idea 22 Dec 2026, like the Bright TV / KornKT cards): the photo fills
    the whole 4:5 frame, a full-width red banner (the label, e.g. "ภาพจริง ไม่ใช่ AI" — only for real photos) and a big
    centred Thai headline over a dark fade at the bottom, small credit under it."""
    lines = "".join(f'<div class="fit line">{t}</div>' for t in c["lines"])
    label = f'<div class="banner"><span class="fit">{c["label"]}</span></div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
.bg{{position:absolute;inset:0;width:1080px;height:1350px;object-fit:cover}}
.shade{{position:absolute;inset:0;background:linear-gradient(to top,rgba(0,0,0,.96) 0%,rgba(0,0,0,.88) 26%,
 rgba(0,0,0,.45) 46%,rgba(0,0,0,0) 62%)}}
.text{{position:absolute;left:0;right:0;bottom:92px;text-align:center}}
.banner{{background:linear-gradient(90deg,rgba(190,20,20,0),#D7261E 14%,#D7261E 86%,rgba(190,20,20,0));
 margin:0 0 22px;padding:8px 0 14px}}
.banner span{{color:#fff;font-weight:700;font-size:78px;line-height:1.2;text-shadow:0 3px 12px rgba(0,0,0,.45)}}
.line{{color:#fff;font-weight:700;font-size:66px;line-height:1.3;padding:0 44px;text-shadow:0 3px 16px rgba(0,0,0,.7)}}
.foot{{position:absolute;left:40px;right:40px;bottom:34px;color:#C9CED8;font-size:24px;text-align:center}}
</style><img class="bg" src="{img}"><div class="shade"></div>{corner}
<div class="text">{label}{lines}</div>{foot}"""


def _lore_html(img: str, c: dict) -> str:
    """Lore Beat cover (วันนี้ในอดีต): aged photo look, label on top, title + date line at the bottom."""
    rows = c["lines"]
    if len(rows) > 1:
        body = "".join(f'<div class="fit line">{t}</div>' for t in rows[:-1])
        body += f'<div class="fit line date">{rows[-1]}</div>'
    else:
        body = "".join(f'<div class="fit line">{t}</div>' for t in rows)
    label = f'<div class="label fit">{c["label"]}</div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
.bg{{position:absolute;inset:0;width:1080px;height:1350px;object-fit:cover;
 filter:sepia(.55) saturate(.6) contrast(1.08) brightness(.92)}}
.vig{{position:absolute;inset:0;background:radial-gradient(ellipse at center,rgba(0,0,0,0) 50%,rgba(0,0,0,.7) 100%)}}
.grain{{position:absolute;inset:0;background-image:url("{GRAIN}");opacity:.10;mix-blend-mode:overlay}}
.top{{position:absolute;left:0;right:0;top:0;height:260px;background:linear-gradient(to bottom,rgba(0,0,0,.75),rgba(0,0,0,0))}}
.bot{{position:absolute;left:0;right:0;bottom:0;height:640px;
 background:linear-gradient(to top,rgba(0,0,0,.93),rgba(0,0,0,.62) 45%,rgba(0,0,0,0))}}
.label{{position:absolute;top:58px;left:60px;right:60px;text-align:center;color:#F3E6CC;font-weight:600;font-size:40px;
 letter-spacing:2px;text-shadow:0 2px 10px rgba(0,0,0,.6)}}
.text{{position:absolute;left:56px;right:56px;bottom:96px;text-align:center}}
.line{{color:#fff;font-weight:700;font-size:84px;line-height:1.28;text-shadow:0 3px 16px rgba(0,0,0,.65)}}
.date{{font-size:46px;font-weight:500;color:#F0D9A8;margin-top:14px}}
.foot{{position:absolute;right:36px;bottom:30px;max-width:1000px;color:#D8CBB3;font-size:22px;text-align:right}}
</style><img class="bg" src="{img}"><div class="vig"></div><div class="grain"></div>
<div class="top"></div><div class="bot"></div>{corner}{label}<div class="text">{body}</div>{foot}"""


def _lore_news_html(img: str, c: dict) -> str:
    """Lore Beat history news card (test from 20 Dec 2026): Sleeper news layout (small label + big Thai headline,
    real photo below) in Lore's brown/sepia tone."""
    lines = "".join(f'<div class="fit line">{t}</div>' for t in c["lines"])
    label = f'<div class="label">{c["label"]}</div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
body{{background:#1A130D}}
.glow{{position:absolute;inset:0;background:
 radial-gradient(900px 600px at 0% 0%,rgba(190,120,50,.22),transparent 60%),
 radial-gradient(800px 600px at 100% 100%,rgba(120,120,130,.14),transparent 60%)}}
.grain{{position:absolute;inset:0;background-image:url("{GRAIN}");opacity:.08;mix-blend-mode:overlay}}
.head{{position:absolute;left:0;right:0;top:0;height:560px;display:flex;flex-direction:column;justify-content:center;
 padding:40px 64px 30px}}
.label{{align-self:flex-start;background:#A3241B;color:#fff;font-weight:600;font-size:34px;line-height:1.35;
 padding:6px 22px 8px;border-radius:10px;margin-bottom:22px}}
.line{{color:#fff;font-weight:700;font-size:76px;line-height:1.3;text-shadow:0 3px 14px rgba(0,0,0,.45)}}
.hl{{color:#F0B85A}}
.photo{{position:absolute;left:0;right:0;bottom:0;height:790px;overflow:hidden}}
.photo img{{width:100%;height:100%;object-fit:cover;display:block;filter:sepia(.35) saturate(.75) contrast(1.05)}}
.photo .corner{{top:24px}}
.foot{{position:absolute;left:0;right:0;bottom:0;padding:40px 36px 18px;text-align:right;color:#E8DCC6;font-size:24px;
 background:linear-gradient(to top,rgba(0,0,0,.75),rgba(0,0,0,0))}}
</style><div class="glow"></div><div class="grain"></div><div class="head">{label}{lines}</div>
<div class="photo"><img src="{img}">{corner}{foot}</div>"""


def _ghost_news_html(img: str, c: dict) -> str:
    """Ghost Beat real-photo card (test from 20 Dec 2026): Sleeper news layout (small label + big Thai headline,
    real photo below) in Ghost's cold blue-green tone."""
    lines = "".join(f'<div class="fit line">{t}</div>' for t in c["lines"])
    label = f'<div class="label">{c["label"]}</div>' if c["label"] else ""
    foot = f'<div class="foot fit">{c["footer"]}</div>' if c["footer"] else ""
    corner = f'<div class="corner">{c["corner"]}</div>' if c["corner"] else ""
    return f"""<style>
body{{background:#06110F}}
.glow{{position:absolute;inset:0;background:
 radial-gradient(900px 600px at 0% 0%,rgba(60,190,160,.20),transparent 60%),
 radial-gradient(800px 600px at 100% 100%,rgba(40,90,120,.22),transparent 60%)}}
.grain{{position:absolute;inset:0;background-image:url("{GRAIN}");opacity:.07;mix-blend-mode:overlay}}
.head{{position:absolute;left:0;right:0;top:0;height:560px;display:flex;flex-direction:column;justify-content:center;
 padding:40px 64px 30px}}
.label{{align-self:flex-start;background:#1F6F62;color:#E9FFF8;font-weight:600;font-size:34px;line-height:1.35;
 padding:6px 22px 8px;border-radius:10px;margin-bottom:22px}}
.line{{color:#fff;font-weight:700;font-size:76px;line-height:1.3;text-shadow:0 3px 14px rgba(0,0,0,.5)}}
.hl{{color:#9BF2D6}}
.photo{{position:absolute;left:0;right:0;bottom:0;height:790px;overflow:hidden}}
.photo img{{width:100%;height:100%;object-fit:cover;display:block;filter:saturate(.55) contrast(1.08) brightness(.88) hue-rotate(-8deg)}}
.tint{{position:absolute;inset:0;background:linear-gradient(to bottom,rgba(10,60,55,.35),rgba(0,0,0,.15))}}
.photo .corner{{top:24px}}
.foot{{position:absolute;left:0;right:0;bottom:0;padding:40px 36px 18px;text-align:right;color:#D3EAE4;font-size:24px;
 background:linear-gradient(to top,rgba(0,0,0,.78),rgba(0,0,0,0))}}
</style><div class="glow"></div><div class="grain"></div><div class="head">{label}{lines}</div>
<div class="photo"><img src="{img}"><div class="tint"></div>{corner}{foot}</div>"""


def _thumb_html(img: str, c: dict) -> str:
    """9:16 clip cover: the story poster on a blurred copy of itself, a big label (EP.1 / EP.2 / PODCAST) on top."""
    label = f'<div class="tl fit">{c["label"]}</div>' if c["label"] else ""
    title = f'<div class="tt fit">{c["lines"][0]}</div>' if c["lines"] else ""
    return f"""<style>
html,body{{width:1080px!important;height:1920px!important}}
.blur{{position:absolute;left:-60px;top:-60px;width:1200px;height:2040px;object-fit:cover;filter:blur(38px) brightness(.45)}}
.poster{{position:absolute;left:0;top:285px;width:1080px;height:1350px;object-fit:cover;
 box-shadow:0 0 60px rgba(0,0,0,.8)}}
.tl{{position:absolute;left:60px;right:60px;top:70px;text-align:center;color:#fff;font-weight:700;font-size:150px;
 line-height:1.1;letter-spacing:4px;text-shadow:0 4px 24px rgba(0,0,0,.85)}}
.tt{{position:absolute;left:50px;right:50px;top:1700px;text-align:center;color:#fff;font-weight:600;font-size:64px;
 line-height:1.25;text-shadow:0 3px 18px rgba(0,0,0,.85)}}
</style><img class="blur" src="{img}"><img class="poster" src="{img}">{label}{title}"""


def _thumb_wide_html(img: str, c: dict) -> str:
    """16:9 cover for a landscape clip (the PODCAST): the poster on the right, a big label and the title on the left,
    so Facebook's page grid, which shows a landscape clip as a thin band, still shows what it is (owner's ask 23 Dec 2026)."""
    label = f'<div class="tl fit">{c["label"]}</div>' if c["label"] else ""
    title = f'<div class="tt">{c["lines"][0]}</div>' if c["lines"] else ""
    return f"""<style>
html,body{{width:1920px!important;height:1080px!important}}
.blur{{position:absolute;left:-60px;top:-60px;width:2040px;height:1200px;object-fit:cover;filter:blur(40px) brightness(.4)}}
.poster{{position:absolute;right:70px;top:60px;width:768px;height:960px;object-fit:cover;box-shadow:0 0 60px rgba(0,0,0,.85)}}
.bar{{position:absolute;left:80px;top:300px;width:220px;height:14px;background:#D7261E}}
.tl{{position:absolute;left:70px;width:960px;top:340px;color:#fff;font-weight:800;font-size:170px;line-height:1.05;
 letter-spacing:6px;text-shadow:0 4px 24px rgba(0,0,0,.85)}}
.tt{{position:absolute;left:80px;width:950px;top:560px;color:#fff;font-weight:700;font-size:84px;line-height:1.3;max-height:330px;overflow:hidden;
 text-shadow:0 3px 18px rgba(0,0,0,.85)}}
</style><img class="blur" src="{img}"><img class="poster" src="{img}"><div class="bar"></div>{label}{title}"""


BUILDERS = {"thumb_wide": _thumb_wide_html, "news": _news_html, "space": _space_html, "space_full": _space_full_html, "lore_cover": _lore_html, "lore_news": _lore_news_html, "ghost_news": _ghost_news_html, "thumb": _thumb_html}
SIZES = {"thumb": (1080, 1920), "thumb_wide": (1920, 1080)}

# shrink any one-line text that is wider than its box (Thai lines are written by hand, never wrapped)
FIT_JS = """() => document.fonts.ready.then(() => {
  for (const el of document.querySelectorAll('.fit')) {
    let size = parseFloat(getComputedStyle(el).fontSize);
    while (el.scrollWidth > el.clientWidth + 1 && size > 18) { size -= 2; el.style.fontSize = size + 'px'; }
  }
  return [...document.fonts].filter(f => f.status === 'loaded').length;
})"""


def card_html(template: str, img_uri: str, card: dict) -> str:
    return (f"<!doctype html><html><head><meta charset='utf-8'><style>{_font_css()}{BASE_CSS}</style></head>"
            f"<body>{BUILDERS[template](img_uri, _parts(card))}</body></html>")


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        pass
    print("installing", PLAYWRIGHT_PIN, flush=True)
    done = subprocess.run([sys.executable, "-m", "pip", "install", "-q", PLAYWRIGHT_PIN], capture_output=True)
    if done.returncode != 0:
        raise MediaError("ติดตั้งตัวทำการ์ดไม่สำเร็จ จะลองใหม่รอบถัดไป")
    from playwright.sync_api import sync_playwright
    return sync_playwright


def _launch(p):
    for kwargs in ({"channel": "chrome"}, {}):
        try:
            return p.chromium.launch(**kwargs)
        except Exception:
            continue
    # last resort: download Playwright's own Chromium (slow, about half a minute)
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], capture_output=True)
    try:
        return p.chromium.launch()
    except Exception:
        raise MediaError("เปิดเบราว์เซอร์สำหรับทำการ์ดไม่ได้") from None


def render_card(template: str, data: bytes, card: dict) -> bytes:
    """Draw the card in Chromium and return JPEG bytes."""
    sync_playwright = _import_playwright()
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "source.jpg"
        open_image(data).save(src, "JPEG", quality=95)
        html_path = Path(tmp) / "card.html"
        html_path.write_text(card_html(template, src.as_uri(), card), encoding="utf-8")
        with sync_playwright() as p:
            browser = _launch(p)
            try:
                w, h = SIZES.get(template, (config.CARD_W, config.CARD_H))
                page = browser.new_page(viewport={"width": w, "height": h})
                page.goto(html_path.as_uri())
                page.wait_for_load_state("load")
                if not page.evaluate(FIT_JS):
                    raise MediaError("โหลดฟอนต์ไทยไม่ขึ้น")
                png = page.screenshot(type="png")
            finally:
                browser.close()
    return to_jpeg(open_image(png))


# Wikimedia answers 429 to browser-like User-Agents from cloud hosts; its policy asks for a
# descriptive one with a contact. It also throttles full-size originals, so on 429 we retry
# after a pause and then fall back to a standard 1280px thumbnail of the same file.
BOT_UA = "BeatAutopostBot/1.0 (https://github.com/pipe2weed-art/beat-autopost; Facebook page autoposter) python-requests"
WIKI_HOSTS = ("upload.wikimedia.org", "commons.wikimedia.org", "wikipedia.org")


def _wiki_thumb(url: str):
    """https://upload.wikimedia.org/wikipedia/commons/a/ab/Name.jpg -> .../commons/thumb/a/ab/Name.jpg/1280px-Name.jpg"""
    m = re.match(r"(https://upload\.wikimedia\.org/wikipedia/[^/]+)/([0-9a-f])/([0-9a-f]{2})/([^/?#]+)$", url)
    if not m:
        return None
    base, a, ab, name = m.groups()
    return f"{base}/thumb/{a}/{ab}/{name}/1280px-{name}"


def _fetch(url: str) -> bytes:
    import time
    wiki = any(h in url for h in WIKI_HOSTS)
    headers = {"User-Agent": BOT_UA if wiki else UA, "Accept": "image/*,*/*;q=0.8"}
    tries = [url, url, url]
    thumb = _wiki_thumb(url) if wiki else None
    if thumb:
        tries += [thumb, thumb]
    last = None
    for i, u in enumerate(tries):
        try:
            r = requests.get(u, headers=headers, timeout=90)
        except requests.RequestException as e:
            last = f"({type(e).__name__})"
            continue
        if r.status_code == 200:
            return r.content
        last = f"(HTTP {r.status_code})"
        if r.status_code not in (429, 503) or i == len(tries) - 1:
            if r.status_code not in (429, 503):
                break
        try:
            wait = float(r.headers.get("Retry-After", "0"))
        except ValueError:
            wait = 0
        time.sleep(min(max(wait, 5 * (i + 1)), 20))
    raise MediaError(f"โหลดภาพจากลิงก์ไม่ได้ {last}")
