"""Weekly numbers per page: views, reactions, comments and shares of every post and clip of the last 7 days.
Read-only. Whatever Facebook refuses to give (e.g. insights without the read_insights permission) shows as "-"."""
import datetime as dt
import json
from pathlib import Path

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


KIND_TH = {"teaser": "ทีเซอร์", "storyency": "สารานุกรมเรื่อง", "podcastclip": "คลิป PODCAST", "ep1clip": "คลิป EP.1",
           "ep2clip": "คลิป EP.2", "fullclip": "คลิปฉบับเต็ม", "news": "ข่าว", "spacecard": "การ์ดอวกาศ", "spacecard2": "การ์ดอวกาศ 15:00", "histcard": "การ์ดประวัติศาสตร์", "ghostcard": "การ์ดภาพจริงผี", "uapclip": "คลิปสั้น UAP ทางการ", "ency": "สารานุกรม",
           "onthisday": "วันนี้ในอดีต", "weapon": "แฟ้มอาวุธ", "person": "บุคคลสำคัญ", "taboo": "ข้อห้ามยามค่ำ",
           "ghostfile": "ทำเนียบผี", "treasure": "สมบัติในประวัติศาสตร์", "artifact": "วัตถุปริศนา", "podcastpost": "โพสต์ PODCAST"}


def tags_from_status(status_dir: Path) -> dict:
    """Facebook object id -> {kind, angle} from the bot's own status files (posts and the clips it commented on)."""
    out = {}
    for f in Path(status_dir).rglob("*.json"):
        try:
            st = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict):
            continue
        tag = {"kind": st.get("kind") or str(st.get("id", "")).rsplit("-", 1)[-1], "angle": st.get("angle") or ""}
        ids = [st.get("post_id"), st.get("object_id")]
        ids += [cs.get("target") for cs in (st.get("comments") or {}).values() if isinstance(cs, dict)]
        for i in ids:
            if i:
                out[str(i)] = tag
                out[str(i).split("_")[-1]] = tag
    return out


def label(items: list[dict], tags: dict) -> None:
    for it in items:
        tag = tags.get(it["id"]) or tags.get(it["id"].split("_")[-1]) or {}
        it["kind_tag"] = tag.get("kind", "")
        it["angle"] = tag.get("angle", "")


def groups(items: list[dict], key: str) -> list[str]:
    """Average views (or engagement when views are missing) per kind or per story style."""
    by = {}
    for it in items:
        k = it.get(key)
        if k:
            by.setdefault(k, []).append(score(it))
    rows = sorted(((sum(v) / len(v), k, len(v)) for k, v in by.items()), reverse=True)
    names = KIND_TH if key == "kind_tag" else {}
    return [f"• {names.get(k, k)} — เฉลี่ย {num(int(avg))} ({n} ชิ้น)" for avg, k, n in rows]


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
        what = " · ".join(x for x in (KIND_TH.get(it.get("kind_tag"), ""), it.get("angle", "")) if x)
        rows.append(f"{n}. {icon} {e(it['title'])}" + (f" <i>[{e(what)}]</i>" if what else "") + f"\n    👁 {num(it['views'])} · ❤️ {num(it['reactions'])}"
                    f" · 💬 {num(it['comments'])}" + (f" · 🔁 {num(it['shares'])}" if it["shares"] is not None else ""))
    out = head + [""] + rows
    unit = "ยอดคนเห็น/ดู" if views else "คะแนนรีแอค+คอมเมนต์+แชร์"
    by_kind, by_angle = groups(items, "kind_tag"), groups(items, "angle")
    if by_kind:
        out += ["", f"📈 <b>แยกตามประเภทโพสต์</b> ({unit})"] + [e(r) for r in by_kind]
    if by_angle:
        out += ["", f"🧪 <b>แยกตามแนวเรื่อง</b> ({unit})"] + [e(r) for r in by_angle]
    return "\n".join(out)
