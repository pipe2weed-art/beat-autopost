"""Settings, paths and secrets (secrets come only from environment variables)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Bangkok")
ROOT = Path(os.environ.get("AUTOPOST_ROOT") or Path(__file__).resolve().parent.parent)

PAGES = {"sleeper": "Sleeper Beat", "lore": "Lore Beat", "ghost": "Ghost Beat"}
GRAPH_VERSION = os.environ.get("GRAPH_API_VERSION", "").strip() or "v27.0"


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


# test_examples forces a dry run on the sample jobs in examples/
EXAMPLES = _flag("TEST_EXAMPLES", False)
# Safe default: if the DRY_RUN variable is missing, nothing is sent to Facebook.
DRY_RUN = True if EXAMPLES else _flag("DRY_RUN", True)
RESET_EXAMPLES = EXAMPLES and _flag("RESET_EXAMPLES", False)

QUEUE_DIR = ROOT / ("examples" if EXAMPLES else "queue")
if EXAMPLES:
    STATUS_DIR = ROOT / "status-dryrun" / "examples"
elif DRY_RUN:
    STATUS_DIR = ROOT / "status-dryrun"
else:
    STATUS_DIR = ROOT / "status"
STATE_DIR = ROOT / "state"
ASSETS_DIR = ROOT / "assets"
RENDERED_DIR = ROOT / "rendered"
FONTS_DIR = ROOT / "fonts"

CARD_W, CARD_H = 1080, 1350

SCHEDULE_MIN_LEAD_MIN = 15      # less than this before publish_at -> post right away
LATE_GRACE_MIN = 60             # photo_url/none jobs up to this late still post right away
REMIND_BEFORE_MIN = 60          # remind about a missing image this long before publish_at
WAIT_IMAGE_UNTIL_HOURS = 6      # after publish_at, stop waiting for an image after this long
COMMENT_GIVE_UP_HOURS = 48
PUBLISH_CHECK_ALERT_MIN = 20    # alert if a scheduled post is still not live this long after
KEEP_DAYS = 3                   # queue folders older than this are ignored
SUMMARY_HOUR = 22
MAX_FB_ATTEMPTS = 3

TEMPLATES = ("news", "space", "lore_cover", "none")
IMAGE_MODES = ("photo_url", "upload", "none", "ai_prompt")


def page_id(page: str) -> str:
    return os.environ.get(f"FB_PAGE_ID_{page.upper()}", "").strip()


def page_token(page: str) -> str:
    return os.environ.get(f"FB_PAGE_TOKEN_{page.upper()}", "").strip()


TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
