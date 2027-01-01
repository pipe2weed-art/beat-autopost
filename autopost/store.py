"""Job files (queue/), per-job status files (status/<id>.json) and shared runtime state (state/)."""
import datetime as dt
import hashlib
import json
import re
import secrets
from pathlib import Path

from . import config, util

FINAL_STATES = {"done", "skipped", "missed", "cancelled", "failed", "moved"}
DATE_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")
ID_RE = re.compile(r"[A-Za-z0-9_.\-]+")
FLAGS = {
    "ready": "ready", "ok": "ready", "go": "ready", "": "ready",
    "hold": "hold", "pause": "hold", "paused": "hold", "wait": "hold", "พัก": "hold",
    "cancel": "cancel", "canceled": "cancel", "cancelled": "cancel", "stop": "cancel", "ยกเลิก": "cancel",
}


def _strs(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ValueError("ต้องเป็นรายการข้อความ")
    return [str(x).strip() for x in value if str(x).strip()]


def comment_key(c: dict) -> str:
    if c.get("key"):
        return "k:" + str(c["key"])
    parts = [c.get("text"), c.get("link"), c.get("link_to"), c.get("on"), c.get("wait_for")]
    if c.get("link_to_2"):  # only when used, so keys of older comments stay the same
        parts.append(c.get("link_to_2"))
    if c.get("photo"):
        parts.append(c.get("photo"))
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


class Job:
    """One queue file. Missing optional fields get safe defaults; broken fields become problems."""

    def __init__(self, data: dict, path: Path):
        self.data = data
        self.path = path
        self.file = util.rel(path)
        self._bad = []
        self.id = str(data.get("id", "")).strip()
        self.page = str(data.get("page", "")).strip().lower()
        self.post = data.get("post", True) is not False
        raw_flag = str(data.get("status") or "ready").strip().lower()
        self.flag = FLAGS.get(raw_flag, raw_flag)
        self.title = str(data.get("title") or self.id)
        self.angle = str(data.get("angle") or "").strip()   # the story's style, e.g. "ไทย · สมคบคิด" (weekly report groups by it)
        self.message = str(data.get("message") or "")
        base = self._time(data.get("_base_time"), None, "_base_time") if data.get("_base_time") else None
        self.publish_at = self._time(data.get("publish_at"), base, "publish_at")
        img = data.get("image") or {}
        if not isinstance(img, dict):
            self._bad.append("image ต้องเป็น { ... }")
            img = {}
        self.mode = str(img.get("mode") or "none").strip().lower()
        if self.mode == "ai_prompt":  # images are made by hand, so it works like upload
            self.mode = "upload"
        self.url = str(img.get("url") or "").strip()
        # extra real photos shown after the first one in the same post (an album of up to 10 photos)
        more = img.get("more") or []
        if not isinstance(more, list):
            self._bad.append("image.more ต้องเป็นรายการลิงก์ภาพ [ ... ]")
            more = []
        self.more = [str(u).strip() for u in more if str(u).strip()]
        self.prompt = str(img.get("prompt") or "").strip()
        self.tool = str(img.get("tool") or "").strip()
        self.tool_note = str(img.get("tool_note") or "").strip()
        # a real photo the owner attaches in the image AI together with the prompt (news / space cards they make)
        self.ref_url = str(img.get("ref_url") or "").strip()
        self.fit = str(img.get("fit") or "pad").strip().lower()
        # zoom on one point of the photo before the card or crop (owner's ask 25 Dec 2026): {"x":0-1,"y":0-1,"zoom":1-6}
        self.focus = None
        fc = img.get("focus")
        if fc is not None:
            try:
                self.focus = {"x": float(fc["x"]), "y": float(fc["y"]), "zoom": float(fc.get("zoom", 2))}
                if not (0 <= self.focus["x"] <= 1 and 0 <= self.focus["y"] <= 1 and 0.5 <= self.focus["zoom"] <= 6):
                    raise ValueError
            except Exception:
                self._bad.append("image.focus ต้องเป็น {\"x\": 0-1, \"y\": 0-1, \"zoom\": 0.5-6}")
                self.focus = None
        card = img.get("card") or {}
        if not isinstance(card, dict):
            self._bad.append("image.card ต้องเป็น { ... }")
            card = {}
        self.template = str(card.get("template") or "none").strip().lower()
        try:
            self.card = {
                "label": str(card.get("label") or ""),
                "lines": _strs(card.get("lines")),
                "highlight": _strs(card.get("highlight")),
                "corner": str(card.get("corner") or ""),
                "footer": str(card.get("footer") or ""),
            }
        except ValueError as err:
            self._bad.append(f"image.card: {err}")
            self.card = {"label": "", "lines": [], "highlight": [], "corner": "", "footer": ""}
        # a clip the owner posts by hand (post: false): remind them at clip_at with the caption to copy
        self.clip_at = self._time(data.get("clip_at"), base, "clip_at") if data.get("clip_at") else None
        self.caption = str(data.get("caption") or "")
        # a question for the owner on Telegram with answer buttons (post: false): {"at", "text", "choices"}
        ask = data.get("ask") if isinstance(data.get("ask"), dict) else {}
        self.ask_text = str(ask.get("text") or "").strip()
        self.ask_choices = [str(c).strip() for c in (ask.get("choices") or []) if str(c).strip()]
        self.ask_at = self._time(ask.get("at"), base, "ask.at") if ask.get("at") else None
        # a watch (post: false): at watch.at, if no job whose id ends with watch.expect (dated on or after this
        # job's date) is in the queue, tell the owner in Telegram with watch.text (e.g. a Claude check got stuck)
        watch = data.get("watch") if isinstance(data.get("watch"), dict) else {}
        self.watch_expect = str(watch.get("expect") or "").strip()
        self.watch_text = str(watch.get("text") or "").strip()
        self.watch_at = self._time(watch.get("at"), base, "watch.at") if watch.get("at") else None
        self.clip_label = str(data.get("clip_label") or "คลิป").strip()
        # cover for that clip: made from the image of another job (usually the story teaser) plus a label
        self.thumb_from = str(data.get("thumb_from") or "").strip()
        self.thumb_label = str(data.get("thumb_label") or "").strip() or self.clip_label.replace("คลิป", "").strip()
        self.thumb_title = str(data.get("thumb_title") or "").strip()  # cover title line; default = the thumb_from job title
        # also post the image as a Page story once the post is live: on by default for the post kinds that
        # pull people to the clips or did best on the pages; "story": true/false in the file overrides it
        kind = self.id.rsplit("-", 1)[-1] if self.id else ""
        story = data.get("story")
        self.story = (story is True or str(story).lower() == "true") if story is not None \
            else kind in config.STORY_KINDS
        self.comments = []
        raw_comments = data.get("comments") or []
        if not isinstance(raw_comments, list):
            self._bad.append("comments ต้องเป็นรายการ [ ... ]")
            raw_comments = []
        for i, c in enumerate(raw_comments, 1):
            if not isinstance(c, dict):
                self._bad.append(f"comments ข้อ {i} ต้องเป็น {{ \"text\": ... }}")
                continue
            try:
                self.comments.append({
                    "key": comment_key(c),
                    "text": str(c.get("text") or ""),
                    "link": str(c.get("link") or "").strip(),
                    "link_to": _strs(c.get("link_to")),
                    "link_to_2": _strs(c.get("link_to_2")),
                    "on": _strs(c.get("on")),
                    "wait_for": _strs(c.get("wait_for")),
                    "fallback_text": str(c.get("fallback_text") or "").strip(),
                    "photo": str(c.get("photo") or "").strip(),
                    "after": self._time(c.get("after"), base, f"comments ข้อ {i}.after") if c.get("after") else None,
                })
            except ValueError as err:
                self._bad.append(f"comments ข้อ {i}: {err}")
        self.date_key = path.parent.name if DATE_DIR.fullmatch(path.parent.name) else ""
        # the style tag is only for the weekly report: changing it must never re-post or re-schedule anything
        self.hash = util.content_hash({k: v for k, v in data.items() if k != "angle"})

    def _time(self, value, base, name):
        if value in (None, ""):
            return None
        if str(value).strip().upper().startswith("AUTO") and not config.EXAMPLES:
            self._bad.append(f"{name}: ใช้ AUTO ได้แค่ในงานตัวอย่าง")
            return None
        try:
            return util.parse_time(value, base)
        except (ValueError, TypeError):
            self._bad.append(f"{name} อ่านเวลาไม่ออก: {value!r} (ใช้แบบ 2026-11-29T12:00:00+07:00)")
            return None

    @property
    def page_name(self) -> str:
        return config.PAGES.get(self.page, self.page)

    def problems(self) -> list[str]:
        p = list(self._bad)
        if not self.id or not ID_RE.fullmatch(self.id):
            p.append("id ว่างหรือมีตัวอักษรที่ใช้ไม่ได้ (ใช้ได้แค่ a-z 0-9 _ - .)")
        if self.page not in config.PAGES:
            p.append(f"page ต้องเป็น sleeper, lore หรือ ghost (ได้ {self.page!r})")
        if self.flag not in ("ready", "hold", "cancel"):
            p.append(f"status ต้องเป็น ready, hold หรือ cancel (ได้ {self.flag!r})")
        if self.post:
            if not self.publish_at and not any("publish_at" in b for b in self._bad):
                p.append("ไม่มี publish_at")
            if not self.message.strip():
                p.append("ไม่มี message")
            if self.mode not in config.IMAGE_MODES:
                p.append(f"image.mode ไม่รู้จัก: {self.mode}")
            if self.mode == "photo_url" and not self.url:
                p.append("image.mode เป็น photo_url แต่ไม่มี url")
            if self.ref_url and self.mode != "upload":
                p.append("image.ref_url (ภาพจริงให้แนบ) ใช้ได้กับ image.mode upload เท่านั้น")
            if self.ref_url and not (self.ref_url.startswith(("https://", "http://", "repo:"))):
                p.append("image.ref_url ต้องเป็นลิงก์ไฟล์ภาพ")
            if self.more and self.mode != "photo_url":
                p.append("image.more (ภาพจริงเพิ่ม) ใช้ได้กับ image.mode photo_url เท่านั้น")
            if len(self.more) > 9:
                p.append("image.more ใส่ได้ไม่เกิน 9 ภาพ (รวมภาพแรกเป็น 10)")
            for u in self.more:
                if not (u.startswith("https://") or u.startswith("http://") or u.startswith("repo:")):
                    p.append(f"image.more มีลิงก์ที่ใช้ไม่ได้: {u[:60]}")
            if self.template not in config.TEMPLATES:
                p.append(f"card.template ไม่รู้จัก: {self.template}")
            if self.template != "none" and not self.card["lines"]:
                p.append("card.template มีการ์ด แต่ card.lines ว่าง")
            if (self.template != "none" and self.mode == "upload"
                    and (re.search(r"[\u0e00-\u0e7f]", self.prompt) or "thai text" in self.prompt.lower())):
                p.append("มีการ์ดที่บอทใส่ตัวหนังสือเอง แต่ image.prompt ยังสั่งให้ AI ใส่ตัวหนังสือไทย "
                         "(ภาพจะมีตัวหนังสือซ้อนกัน) ตัดส่วนข้อความออกจาก prompt")
            if self.template != "none" and self.mode == "none":
                p.append("การ์ดต้องมีภาพ (image.mode เป็น none ไม่ได้)")
            if self.fit not in ("pad", "crop", "original"):
                p.append(f"image.fit ต้องเป็น pad, crop หรือ original (ได้ {self.fit!r})")
        elif not self.comments and not self.ask_text and not self.watch_expect:
            p.append("post เป็น false แต่ไม่มี comments")
        if self.ask_text and (self.post or not self.ask_at or not 2 <= len(self.ask_choices) <= 4):
            p.append("ask ใช้ได้เฉพาะ post: false และต้องมี ask.at และ ask.choices 2-4 ข้อ")
        if self.watch_expect and (self.post or not self.watch_at or not self.watch_text):
            p.append("watch ใช้ได้เฉพาะ post: false และต้องมี watch.at, watch.expect และ watch.text")
        if not self.post and self.mode not in ("none", "upload"):
            p.append("งานคลิปที่ลงเอง ใช้ image.mode ได้แค่ upload (ภาพปกคลิป) หรือ none")
        if not self.post and self.mode == "upload" and not (self.prompt and self.clip_at):
            p.append("ภาพปกคลิป (image.mode upload) ต้องมี image.prompt และ clip_at")
        if self.post and (self.clip_at or self.caption):
            p.append("clip_at / caption ใช้ได้เฉพาะงานคลิปที่ลงเอง (post: false)")
        if self.thumb_from and self.post:
            p.append("thumb_from ใช้ได้เฉพาะงานคลิปที่ลงเอง (post: false)")
        if self.caption and not self.clip_at:
            p.append("มี caption แต่ไม่มี clip_at (เวลาที่จะลงคลิป)")
        keys = set()
        for i, c in enumerate(self.comments, 1):
            if not c["text"].strip() and not c["link"]:
                p.append(f"comments ข้อ {i} ว่าง")
            if not self.post and not c["on"]:
                p.append(f"comments ข้อ {i}: งานที่ไม่โพสต์เอง (post: false) ต้องบอก on ว่าจะคอมเมนต์ใต้คลิปไหน")
            if "{link}" in c["text"] and not (c["link"] or c["link_to"]):
                p.append(f"comments ข้อ {i} มี {{link}} แต่ไม่มี link หรือ link_to")
            if c["photo"] and not c["photo"].startswith(("http://", "https://")):
                p.append(f"comments ข้อ {i}.photo ต้องเป็นลิงก์ไฟล์ภาพ http(s)")
            if c["link_to_2"] and "{link2}" not in c["text"]:
                p.append(f"comments ข้อ {i} มี link_to_2 แต่ข้อความไม่มี {{link2}} บอกตำแหน่งลิงก์ที่สอง")
            if "{link2}" in c["text"] and not c["link_to_2"]:
                p.append(f"comments ข้อ {i} มี {{link2}} แต่ไม่มี link_to_2")
            if "{link2}" in c["fallback_text"]:
                p.append(f"comments ข้อ {i}: fallback_text ใส่ {{link2}} ไม่ได้")
            if "{link}" in c["fallback_text"]:
                p.append(f"comments ข้อ {i}: fallback_text ใส่ {{link}} ไม่ได้ (ใช้ตอนหาลิงก์ไม่เจอ)")
            if c["key"] in keys:
                p.append(f"comments ข้อ {i} ซ้ำกับข้อก่อนหน้า")
            keys.add(c["key"])
        return p

    def newest_date(self) -> str:
        dates = [self.date_key] if self.date_key else []
        if self.publish_at:
            dates.append(self.publish_at.strftime("%Y-%m-%d"))
        dates += [c["after"].strftime("%Y-%m-%d") for c in self.comments if c["after"]]
        if self.clip_at:
            dates.append(self.clip_at.strftime("%Y-%m-%d"))
        if self.watch_at:
            dates.append(self.watch_at.strftime("%Y-%m-%d"))
        return max(dates) if dates else ""

    def status_path(self) -> Path:
        return status_path(self.id)


def status_path(job_id: str) -> Path:
    return config.STATUS_DIR / f"{job_id}.json"


def load_jobs(current: dt.datetime) -> tuple[list[Job], list[tuple[str, str]]]:
    """(good jobs, [(file, problem text)]). One bad file never stops the others."""
    jobs, bad, seen = [], [], {}
    if not config.QUEUE_DIR.exists():
        return jobs, bad
    oldest = (current - dt.timedelta(days=config.KEEP_DAYS)).strftime("%Y-%m-%d")
    for path in sorted(config.QUEUE_DIR.rglob("*.json")):
        old_folder = DATE_DIR.fullmatch(path.parent.name) and path.parent.name < oldest
        data = util.read_json(path)
        if not isinstance(data, dict):
            if not old_folder:
                bad.append((util.rel(path), "อ่าน JSON ไม่ได้ (รูปแบบผิด)"))
            continue
        if config.EXAMPLES:
            # AUTO+N times count from the first run that saw the example, so they stay put
            prev = util.read_json(status_path(str(data.get("id", "")).strip())) or {}
            data["_base_time"] = prev.get("base_time") or util.iso(current)
        try:
            job = Job(data, path)
            probs = job.problems()
        except Exception as err:  # never let one file stop the run
            bad.append((util.rel(path), f"อ่านไฟล์ไม่ได้ ({type(err).__name__})"))
            continue
        if job.newest_date() and job.newest_date() < oldest:
            continue
        if probs:
            bad.append((util.rel(path), "; ".join(probs)))
            continue
        if job.id in seen:
            bad.append((util.rel(path), f"id {job.id} ซ้ำกับ {seen[job.id]} ข้ามไฟล์นี้"))
            continue
        seen[job.id] = util.rel(path)
        jobs.append(job)
    return jobs, bad


def new_status(job_id: str) -> dict:
    return {"id": job_id, "state": "new", "created": util.iso(util.now())}


def fill_status(st: dict) -> dict:
    if not isinstance(st.get("comments"), dict):
        st["comments"] = {}
    for key in ("notified", "errors", "log"):
        st.setdefault(key, [])
    return st


def load_status(job: Job) -> dict:
    st = util.read_json(job.status_path())
    if not isinstance(st, dict):
        st = new_status(job.id)
    fill_status(st)
    for c in job.comments:
        st["comments"].setdefault(c["key"], {"state": "pending"})
    return st


def save_status_dict(st: dict) -> None:
    st["updated"] = util.iso(util.now())
    st["log"] = [util.scrub(x) for x in st.get("log", [])][-40:]
    st["errors"] = [util.scrub(x) for x in st.get("errors", [])][-20:]
    util.write_json(status_path(st["id"]), st)


def other_statuses(skip: set[str]) -> list[dict]:
    """Recent status files whose job is not loaded this run (file removed, renamed or broken)."""
    out = []
    if not config.STATUS_DIR.exists():
        return out
    cutoff = util.now() - dt.timedelta(days=config.STATE_KEEP_DAYS)
    for path in config.STATUS_DIR.glob("*.json"):
        if path.stem in skip:
            continue
        st = util.read_json(path)
        if not isinstance(st, dict) or not st.get("id"):
            continue
        updated = util.parse_time(st.get("updated")) if st.get("updated") else None
        if updated and updated < cutoff:
            continue
        out.append(fill_status(st))
    return out


class Runtime:
    """Shared state across runs and modes: Telegram offset, buttons, message links, held-over updates."""

    def __init__(self):
        self.path = config.STATE_DIR / "runtime.json"
        self.data = util.read_json(self.path, {}) or {}
        self.data.setdefault("tg_offset", 0)
        self.data.setdefault("msg_map", {})      # telegram message id -> {job, kind, mode, at}
        self.data.setdefault("keys", {})         # random button keys -> payload
        self.data.setdefault("alerts", {})       # one-off warnings already sent -> {at}
        self.data.setdefault("deferred", {})     # mode -> Telegram updates that belong to that mode
        self.data.setdefault("summary_date", "")
        for old in ("waiting", "key_seq"):
            self.data.pop(old, None)

    def map_msg(self, msg_id, job_id: str, kind: str) -> None:
        if msg_id:
            self.data["msg_map"][str(msg_id)] = {"job": job_id, "kind": kind, "mode": config.MODE,
                                                 "at": util.iso(util.now())}

    def lookup(self, msg_id):
        return self.data["msg_map"].get(str(msg_id)) if msg_id else None

    def new_key(self, payload: dict) -> str:
        while True:
            key = secrets.token_hex(5)
            if key not in self.data["keys"]:
                break
        self.data["keys"][key] = dict(payload, mode=config.MODE, at=util.iso(util.now()))
        return key

    def defer(self, mode: str, update: dict) -> None:
        self.data["deferred"].setdefault(mode, []).append({"at": util.iso(util.now()), "update": update})

    def take_deferred(self) -> list[dict]:
        """[{at, update}] held for this mode (removed from the list: each is handled once)."""
        return list(self.data["deferred"].pop(config.MODE, []))

    def save(self) -> None:
        cutoff = util.now() - dt.timedelta(days=config.STATE_KEEP_DAYS)

        def fresh(v):
            return (util.parse_time(v.get("at")) or util.now()) >= cutoff

        for name in ("msg_map", "keys", "alerts"):
            self.data[name] = {k: v for k, v in self.data[name].items() if fresh(v)}
        self.data["deferred"] = {m: [d for d in v if fresh(d)] for m, v in self.data["deferred"].items()}
        self.data["deferred"] = {m: v for m, v in self.data["deferred"].items() if v}
        util.write_json(self.path, self.data)
