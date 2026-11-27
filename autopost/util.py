"""Small helpers: time, JSON files, Thai date text, HTML escaping."""
import datetime as dt
import hashlib
import html
import json
import os
import re
from pathlib import Path

from . import config

_FAKE_NOW = os.environ.get("AUTOPOST_FAKE_NOW", "").strip()  # used by tests only

TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
TH_DAYS = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]


def now() -> dt.datetime:
    if _FAKE_NOW:
        return parse_time(_FAKE_NOW)
    return dt.datetime.now(config.TZ)


def set_fake_now(value: str) -> None:
    """Tests only."""
    global _FAKE_NOW
    _FAKE_NOW = value


def parse_time(value, base: dt.datetime | None = None) -> dt.datetime | None:
    """ISO time -> aware datetime in Bangkok time. 'AUTO+90' = base + 90 min (examples only)."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    m = re.fullmatch(r"AUTO([+-]\d+)", s)
    if m:
        return (base or now()).replace(second=0, microsecond=0) + dt.timedelta(minutes=int(m.group(1)))
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=config.TZ)
    return t.astimezone(config.TZ)


def iso(t: dt.datetime | None) -> str:
    return t.astimezone(config.TZ).isoformat(timespec="seconds") if t else ""


def th_time(t: dt.datetime | None) -> str:
    if not t:
        return "-"
    t = t.astimezone(config.TZ)
    return f"{TH_DAYS[t.weekday()]} {t.day} {TH_MONTHS[t.month - 1]} {t:%H:%M}"


def th_date(t: dt.datetime) -> str:
    t = t.astimezone(config.TZ)
    return f"{t.day} {TH_MONTHS[t.month - 1]} {t.year}"


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError, IsADirectoryError):
        return default


def write_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def short(text: str, n: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def content_hash(job: dict) -> str:
    keep = {k: job.get(k) for k in ("post", "publish_at", "message", "image", "status", "page")}
    return hashlib.sha256(json.dumps(keep, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(config.ROOT.resolve()))
    except ValueError:
        return str(path)


def scrub(text) -> str:
    """Remove any secret value from text before it is logged, saved or sent."""
    text = str(text)
    secrets = [config.TG_TOKEN] + [config.page_token(p) for p in config.PAGES]
    for value in secrets:
        if value and len(value) > 8:
            text = text.replace(value, "***")
    return re.sub(r"bot\d+:[A-Za-z0-9_-]{20,}", "bot***", text)


def len16(text: str) -> int:
    """Length the way Telegram counts it (UTF-16 code units: emoji count 2)."""
    return len(text.encode("utf-16-le")) // 2


def cut16(text: str, limit: int) -> str:
    if len16(text) <= limit:
        return text
    out, used = [], 0
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if used + n > limit - 1:
            break
        out.append(ch)
        used += n
    return "".join(out) + "…"


def norm_text(text: str) -> str:
    """For matching our own post on Facebook: the whole text, ignoring spacing differences."""
    return re.sub(r"\s+", " ", str(text or "")).strip()
