"""Weekly numbers per page: views, reactions, comments and shares of every post and clip of the last 7 days.
Read-only. Whatever Facebook refuses to give (e.g. insights without the read_insights permission) shows as "-"."""
import datetime as dt

from . import util
from .fb import FB, FBError

POST_VIEW_METRICS = ("post_media_view", "post_impressions_unique", "post_impressions")
VIDEO_VIEW_KEYS = ("blue_reels_play_count", "fb_reels_total_plays", "total_video_views", "post_video_views")
COUNT_FIELDS = "reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0)"


def _total(obj: dict, key: str) -> int:
    return int((((obj or {}).get(key) or {}).get("summary") or {}).get("total_count") or 0)


def _value(row: dict):
    vals = (row or {}).get("values") or []
    if not vals:
        return None
    v = vals[-1].get("value")
    if isinstance(v, dict):
        return int(sum(x for x in v.values() if isinstance(x, (int, float))))
    return int(v or 0)


def _title(text: str) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return util.short(line.strip(), 42)
    return "(ไม่มีข้อความ)"


class Collector:
    def __init__(self, fb: FB):
        self.fb = fb
        self.metric = None      # the post view metric that worked, so the others are not tried every time
        self.metric_dead = False

    def post_views(self, pid: str):
        if self.metric_dead:
            return None
        for m in ([self.metric] if self.metric else POST_VIEW_METRICS):
            try:
                data = self.fb._call("GET", f"{pid}/insights", {"metric": m})
            except FBError:
                continue
            for row in data.get("data") or []:
                v = _value(row)
                if v is not None:
                    self.metric = m
                    return v
        if not self.metric:
            self.metric_dead = True
        return None

    def video_views(self, vid: str):
        try:
            data = self.fb._call("GET", f"{vid}/video_insights", {})
        except FBError:
            return None
        rows = {r.get("name"): r for r in data.get("data") or []}
        for k in VIDEO_VIEW_KEYS:
            if k in rows:
                v = _value(rows[k])
                if v is not None:
                    return v
        return None

    def collect(self, since: dt.datetime) -> list[dict]:
        items = []
        since_fb = since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        videos = [v for v in self.fb.videos() if v["created"] and v["created"] >= since_fb]
        vids = {v["id"] for v in videos}
        try:
            posts = list(self.fb._pages(f"{self.fb.page_id}/posts", {
                "fields": "id,message,created_time,permalink_url,shares," + COUNT_FIELDS,
                "since": str(int(since.timestamp())), "limit": "50"}, max_pages=3))
        except FBError:
            posts = []
        for p in posts:
            pid = str(p.get("id", ""))
            link = str(p.get("permalink_url") or "")
            if not pid or pid.split("_")[-1] in vids or "/reel/" in link or "/videos/" in link:
                continue  # clips are counted below with their play counts
            items.append({"kind": "post", "id": pid, "title": _title(p.get("message")), "link": link,
                          "created": str(p.get("created_time") or ""), "views": self.post_views(pid),
                          "reactions": _total(p, "reactions"), "comments": _total(p, "comments"),
                          "shares": int((p.get("shares") or {}).get("count") or 0)})
        for v in videos:
            counts = {}
            for fields in (COUNT_FIELDS, "likes.summary(total_count).limit(0),comments.summary(total_count).limit(0)"):
                try:
                    counts = self.fb._call("GET", v["id"], {"fields": fields})
                    break
                except FBError:
                    continue
            items.append({"kind": "clip", "id": v["id"], "title": _title(v["description"]), "link": v["link"],
                          "created": v["created"], "views": self.video_views(v["id"]),
                          "reactions": _total(counts, "reactions") or _total(counts, "likes"),
                          "comments": _total(counts, "comments"), "shares": None})
        return items


def score(it: dict) -> float:
    if it.get("views") is not None:
        return it["views"]
    return it["reactions"] + 2 * it["comments"] + 3 * (it.get("shares") or 0)


def num(v) -> str:
    return "-" if v is None else f"{v:,}"


def page_text(name: str, items: list[dict], since: dt.datetime, until: dt.datetime, e) -> str:
    posts = [i for i in items if i["kind"] == "post"]
    clips = [i for i in items if i["kind"] == "clip"]
    views = [i["views"] for i in items if i["views"] is not None]
    head = [f"📊 <b>รายงานสัปดาห์ · {e(name)}</b> ({util.th_date(since)} – {util.th_date(until)})",
            f"โพสต์ {len(posts)} · คลิป {len(clips)} · 👁 คนเห็น/ดูรวม {num(sum(views)) if views else '-'}"
            f" · ❤️ {num(sum(i['reactions'] for i in items))} · 💬 {num(sum(i['comments'] for i in items))}"
            f" · 🔁 {num(sum(i['shares'] or 0 for i in items))}"]
    if not items:
        return "\n".join(head + ["ไม่มีโพสต์หรือคลิปในสัปดาห์นี้"])
    if not views:
        head.append("<i>ยังดึงยอดคนเห็นไม่ได้ (Token อาจไม่มีสิทธิ์ดูสถิติ) เรียงตามรีแอค คอมเมนต์ แชร์แทน</i>")
    rows = []
    for n, it in enumerate(sorted(items, key=score, reverse=True)[:30], 1):
        icon = "🎬" if it["kind"] == "clip" else "📝"
        rows.append(f"{n}. {icon} {e(it['title'])}\n    👁 {num(it['views'])} · ❤️ {num(it['reactions'])}"
                    f" · 💬 {num(it['comments'])}" + (f" · 🔁 {num(it['shares'])}" if it["shares"] is not None else ""))
    return "\n".join(head + [""] + rows)
