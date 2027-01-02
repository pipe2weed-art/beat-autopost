"""Settings, paths and secrets (secrets come only from environment variables)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Bangkok")
ROOT = Path(os.environ.get("AUTOPOST_ROOT") or Path(__file__).resolve().parent.parent)

PAGES = {"sleeper": "Sleeper Beat", "lore": "Lore Beat", "ghost": "Ghost Beat"}
GRAPH_VERSION = os.environ.get("GRAPH_API_VERSION", "").strip() or "v27.0"


def _flag(name: str, default: bool) -> bool:
    """Only clear words count; anything else (empty, a typo) keeps the safe default."""
    value = (os.environ.get(name) or "").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


# test_examples forces a dry run on the sample jobs in examples/
EXAMPLES = _flag("TEST_EXAMPLES", False)
# Safe default: if DRY_RUN is missing or misspelled, nothing is sent to Facebook.
DRY_RUN = True if EXAMPLES else _flag("DRY_RUN", True)
RESET_EXAMPLES = EXAMPLES and _flag("RESET_EXAMPLES", False)
MODE = "examples" if EXAMPLES else ("dry" if DRY_RUN else "live")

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
REPLY_BY_MIN = 45               # "send the image before" time shown to the owner: cron-job.org runs the bot at :07 and :37,
                                # so a reply this early is always seen in time to schedule
WAIT_IMAGE_UNTIL_HOURS = 6      # after publish_at, stop waiting for an image after this long
COMMENT_GIVE_UP_HOURS = 48
COMMENT_FALLBACK_MIN = 90       # a comment waiting for a link posts its fallback_text after this long
PUBLISH_CHECK_ALERT_MIN = 20    # alert if a scheduled post is still not live this long after
KEEP_DAYS = 3                   # jobs whose folder date and publish date are both older are ignored
STATE_KEEP_DAYS = 35            # Telegram buttons / message links live this long (posts can be 29 days ahead)
TAKE_BACK_BEFORE_MIN = 3        # never pull a scheduled post back this close to (or after) its time
STORY_KINDS = {"teaser", "storyency", "news", "spacecard", "spacecard2", "histcard", "ghostcard", "onthisday", "taboo", "ghostshort", "ghostspot", "ghostwhatif", "whatif", "detailcard", "newyear", "yearend", "ghostnet", "skytonight"}   # posts that also go up as a Page story (onthisday and taboo added 15 Dec 2026: Lore and Ghost had too few stories)
STORY_WITHIN_HOURS = 6          # only post the story while the post is this fresh
SUMMARY_HOUR = 22
QUEUE_CHECK_AT = (10, 0)          # if a page has no daily post queued for today by then, alert the owner (Claude may be out of usage)
BRIEF_AT = (8, 30)               # morning to-do list for the owner (first run after 08:30)
COVER_ASK_HOURS = 30            # ask for a clip's own cover this long before the clip
REPORT_WEEKDAY = 6                # weekly numbers report: Sunday (Monday = 0)
REPORT_HOUR = 21
LIKE_COMMENTS_HOURS = 48         # like viewers' comments on our posts and clips this long after they go up
LIKE_PER_RUN = 40                # at most this many likes per post or clip in one run
# story cycles: (first teaser day, days per cycle). The nightly summary warns when a teaser day in the next
# STORY_WARN_DAYS days has no "<date>-<page>-teaser" job yet, so the owner orders the next story in time.
STORY_CYCLES = {"sleeper": ("2026-11-13", 2), "lore": ("2026-12-20", 6), "ghost": ("2026-12-22", 6)}  # 6-day cycle from 17 Dec 2026: S, L, S, G, S, rest
STORY_WARN_DAYS = 2
MAX_FB_ATTEMPTS = 3

TEMPLATES = ("news", "space", "space_full", "lore_cover", "lore_news", "ghost_news", "none")
IMAGE_MODES = ("photo_url", "upload", "none", "ai_prompt")


def page_id(page: str) -> str:
    return os.environ.get(f"FB_PAGE_ID_{page.upper()}", "").strip()


def page_token(page: str) -> str:
    return os.environ.get(f"FB_PAGE_TOKEN_{page.upper()}", "").strip()


TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
