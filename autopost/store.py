"""Job files (queue/), per-job status files (status/) and shared runtime state (state/)."""
import datetime as dt
import re
from pathlib import Path

from . import config, util

FINAL_STATES = {"done", "skipped", "missed", "cancelled", "failed"}
DATE_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")


class Job:
    """One queue file. Missing optional fields get safe defaults."""

    def __init__(self, data: dict, path: Path):
        self.data = data
        self.path = path
        self.id = str(data.get("id", "")).strip()
        self.page = str(data.get("page", "")).strip().lower()
        self.post = bool(data.get("post", True))
        self.flag = str(data.get("status", "ready")).strip().lower()
        self.title = str(data.get("title") or self.id)
        self.message = str(data.get("message") or "")
        base = util.parse_time(data.get("_base_time")) if data.get("_base_time") else None
        self.publish_at = util.parse_time(data.get("publish_at"), base)
        img = dict(data.get("image") or {})
        self.mode = str(img.get("mode") or "none").strip().lower()
        if self.mode == "ai_prompt":  # images are made by hand, so treat it like upload
            self.mode = "upload"
        self.url = str(img.get("url") or "").strip()
        self.prompt = str(img.get("prompt") or "").strip()
        self.tool = str(img.get("tool") or "").strip()
        self.tool_note = str(img.get("tool_note") or "").strip()
        self.fit = str(img.get("fit") or "pad").strip().lower()
        card = dict(img.get("card") or {})
        self.template = str(card.get("template") or "none").strip().lower()
        self.card = {
            "label": str(card.get("label") or ""),
            "lines": [str(x) for x in (card.get("lines") or []) if str(x).strip()],
            "highlight": [str(x) for x in (card.get("highlight") or []) if str(x).strip()],
            "corner": str(card.get("corner") or ""),
            "footer": str(card.get("footer") or ""),
        }
        self.comments = []
        for c in data.get("comments") or []:
            c = dict(c or {})
            self.comments.append({
                "text": str(c.get("text") or ""),
                "link": str(c.get("link") or "").strip(),
                "link_to": [str(x) for x in (c.get("link_to") or []) if str(x).strip()],
                "on": [str(x) for x in (c.get("on") or []) if str(x).strip()],
                "wait_for": [str(x) for x in (c.get("wait_for") or []) if str(x).strip()],
                "after": util.parse_time(c.get("after"), base) if c.get("after") else None,
            })
        # status files live in a folder named like the queue folder (a date, or "examples")
        self.date_key = path.parent.name or "undated"
        self.hash = util.content_hash(data)

    @property
    def page_name(self) -> str:
        return config.PAGES.get(self.page, self.page)

    def problems(self) -> list[str]:
        p = []
        if not self.id or not re.fullmatch(r"[A-Za-z0-9_.\-]+", self.id):
            p.append("id ว่างหรือมีตัวอักษรที่ใช้ไม่ได้ (ใช้ได้แค่ a-z 0-9 _ - .)")
        if self.page not in config.PAGES:
            p.append(f"page ต้องเป็น sleeper, lore หรือ ghost (ได้ {self.page!r})")
        if self.post:
            if not self.publish_at:
                p.append("ไม่มี publish_at")
            if not self.message.strip():
                p.append("ไม่มี message")
            if self.mode not in config.IMAGE_MODES:
                p.append(f"image.mode ไม่รู้จัก: {self.mode}")
            if self.mode == "photo_url" and not self.url:
                p.append("image.mode เป็น photo_url แต่ไม่มี url")
            if self.template not in config.TEMPLATES:
                p.append(f"card.template ไม่รู้จัก: {self.template}")
            if self.template != "none" and not self.card["lines"]:
                p.append("card.template มีการ์ด แต่ card.lines ว่าง")
            if self.template != "none" and self.mode == "none":
                p.append("การ์ดต้องมีภาพ (image.mode เป็น none ไม่ได้)")
            if self.fit not in ("pad", "crop", "original"):
                p.append(f"image.fit ต้องเป็น pad, crop หรือ original (ได้ {self.fit!r})")
            if self.flag not in ("ready", "hold", "cancel"):
                p.append(f"status ต้องเป็น ready, hold หรือ cancel (ได้ {self.flag!r})")
        elif not self.comments:
            p.append("post เป็น false แต่ไม่มี comments")
        for i, c in enumerate(self.comments, 1):
            if not c["text"].strip() and not c["link"]:
                p.append(f"comments ข้อ {i} ว่าง")
            if not self.post and not c["on"]:
                p.append(f"comments ข้อ {i}: งานที่ไม่โพสต์เอง (post: false) ต้องบอก on ว่าจะคอมเมนต์ใต้คลิปไหน")
        return p

    def status_path(self) -> Path:
        return config.STATUS_DIR / self.date_key / f"{self.id}.json"


def load_jobs(current: dt.datetime) -> tuple[list[Job], list[str]]:
    jobs, errors, seen = [], [], set()
    if not config.QUEUE_DIR.exists():
        return jobs, errors
    oldest = (current - dt.timedelta(days=config.KEEP_DAYS)).strftime("%Y-%m-%d")
    for path in sorted(config.QUEUE_DIR.rglob("*.json")):
        if DATE_DIR.fullmatch(path.parent.name) and path.parent.name < oldest:
            continue
        data = util.read_json(path)
        if not isinstance(data, dict):
            errors.append(f"อ่านไฟล์ {util.rel(path)} ไม่ได้ (JSON ผิดรูปแบบ)")
            continue
        if config.EXAMPLES:
            # AUTO+N times count from the first run that saw the example, so they stay put
            prev = util.read_json(config.STATUS_DIR / path.parent.name / f"{data.get('id')}.json") or {}
            data["_base_time"] = prev.get("base_time") or util.iso(current)
        job = Job(data, path)
        probs = job.problems()
        if probs:
            errors.append(f"ไฟล์ {util.rel(path)}: " + "; ".join(probs))
            continue
        if job.id in seen:
            errors.append(f"id ซ้ำ: {job.id} ({util.rel(path)}) ข้ามไฟล์นี้")
            continue
        seen.add(job.id)
        jobs.append(job)
    return jobs, errors


def load_status(job: Job) -> dict:
    st = util.read_json(job.status_path())
    if not isinstance(st, dict):
        st = {"id": job.id, "state": "new", "created": util.iso(util.now())}
    st.setdefault("comments", [])
    while len(st["comments"]) < len(job.comments):
        st["comments"].append({"state": "pending"})
    st.setdefault("notified", [])
    st.setdefault("errors", [])
    st.setdefault("log", [])
    return st


def save_status(job: Job, st: dict) -> None:
    st["updated"] = util.iso(util.now())
    st["log"] = st.get("log", [])[-40:]
    st["errors"] = st.get("errors", [])[-20:]
    util.write_json(job.status_path(), st)


class Runtime:
    """Shared state across runs and modes: Telegram offset, message map, waiting list."""

    def __init__(self):
        self.path = config.STATE_DIR / "runtime.json"
        self.data = util.read_json(self.path, {}) or {}
        self.data.setdefault("tg_offset", 0)
        self.data.setdefault("msg_map", {})      # telegram message id -> {job, kind, at}
        self.data.setdefault("keys", {})         # short callback keys -> payload
        self.data.setdefault("alerts", {})       # one-off warnings already sent -> {at}
        self.data.setdefault("summary_date", "")
        self.data.setdefault("key_seq", 0)
        self.data.pop("waiting", None)

    def map_msg(self, msg_id, job_id: str, kind: str, status_path: str = "") -> None:
        if msg_id:
            self.data["msg_map"][str(msg_id)] = {"job": job_id, "kind": kind, "status": status_path,
                                                 "at": util.iso(util.now())}

    def lookup(self, msg_id):
        return self.data["msg_map"].get(str(msg_id)) if msg_id else None

    def new_key(self, payload: dict) -> str:
        self.data["key_seq"] += 1
        key = format(self.data["key_seq"], "x")
        payload = dict(payload, at=util.iso(util.now()))
        self.data["keys"][key] = payload
        return key

    def save(self) -> None:
        cutoff = util.now() - dt.timedelta(days=7)
        for name in ("msg_map", "keys", "alerts"):
            self.data[name] = {
                k: v for k, v in self.data[name].items()
                if (util.parse_time(v.get("at")) or util.now()) >= cutoff
            }
        util.write_json(self.path, self.data)
