"""One run: read Telegram, move every job one step forward, send alerts, save state.

Job states (status file "state"):
  new -> wait_image (upload jobs, until the photo arrives) -> scheduled (on Facebook, waiting for its time)
  -> live (on the page) -> done (comments finished too)
  ready     = has everything but could not go to Facebook yet (error, too far ahead, retry next run)
  ask_late  = too late to post on time, asked on Telegram whether to post now
  comments  = comment-only job (post: false), waiting for the clip
  final: cancelled, skipped, missed, failed, moved (the job was renamed and its post now belongs to the new id)

Safety rules that the code below keeps:
  * before creating a post or a comment, look on the page for one with the same text; if it is there, use it
  * a scheduled post is only taken back after Facebook says it is not live yet, and never in the last
    TAKE_BACK_BEFORE_MIN minutes before its time
  * a new image is made before the old scheduled post is taken back, so a bad image never loses the post
  * nothing is written to Facebook in DRY_RUN or examples mode
"""
import datetime as dt
import hashlib
import re
import shutil
import traceback

from . import config, media, report, util
import json
from .fb import FB, FBError
from .media import MediaError
from .store import (FINAL_STATES, Runtime, fill_status, load_jobs, load_status, new_status, other_statuses,
                    save_status_dict)
from .tg import TG, TGError

MIN = dt.timedelta(minutes=1)
TOOLS = {"chatgpt": "ChatGPT", "gemini": "Gemini", "flow": "Flow"}
ICON = {"new": "⏳", "ready": "⏳", "wait_image": "🎨", "ask_late": "❓", "scheduled": "📅", "live": "✅",
        "done": "✅", "comments": "💬", "cancelled": "🗑", "skipped": "⏭", "missed": "❌", "failed": "❌",
        "moved": "↪️"}
STATE_TH = {"new": "รอคิว", "ready": "รอลองใหม่", "wait_image": "รอภาพ", "ask_late": "รอตอบว่าจะโพสต์ไหม",
            "scheduled": "ตั้งเวลาแล้ว", "live": "ขึ้นแล้ว", "done": "ขึ้นแล้ว", "comments": "รอคลิป",
            "cancelled": "ยกเลิก", "skipped": "ข้าม", "missed": "พลาด", "failed": "ไม่สำเร็จ", "moved": "ย้ายไปงานใหม่"}


def e(text) -> str:
    return util.esc(text)


def short_hash(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def fb_time(t: dt.datetime) -> str:
    """Facebook created_time format, so plain string comparison works."""
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


class _Ready(Exception):
    """Carries a finished cover out of the try block in clip_thumb."""
    def __init__(self, jpeg: bytes):
        super().__init__("ready")
        self.jpeg = jpeg


class Runner:
    def __init__(self):
        self.now = util.now()
        self.rt = Runtime()
        self.tg = TG()
        self.fbs = {}
        self.jobs, self.by_id, self.st = [], {}, {}
        self.others = {}       # status files of jobs not loaded this run (removed, renamed, broken)
        self.saved = {}        # id -> hash of the status as last written
        self.tg_broken = False
        self.crashed = False
        self.stop_tried = set()  # cancel already tried this run (do not hit Facebook twice in one run)
        self.want_report = None  # reply-to message id when the owner asked for the report now

    # ------------------------------------------------------------------ helpers
    def fb(self, page: str) -> FB:
        if page not in self.fbs:
            self.fbs[page] = FB(page)
        return self.fbs[page]

    def say(self, text, buttons=None, reply_to=None, job=None, kind="info", photo=None, job_id=None):
        if config.EXAMPLES:
            text = "🧪 <i>ตัวอย่างทดสอบ</i>\n" + text
        elif config.DRY_RUN:
            text = "🧪 <i>ทดลอง ยังไม่โพสต์จริง</i>\n" + text
        try:
            if photo:
                mid = self.tg.send_photo(photo, text, buttons)
            else:
                mid = self.tg.send(text, buttons, reply_to)
        except TGError as err:
            print("telegram:", util.scrub(err), flush=True)
            self.tg_broken = True
            return None
        jid = job.id if job is not None else job_id
        if jid:
            self.rt.map_msg(mid, jid, kind)
        for row in buttons or []:  # tie each button to the message it sits on
            for _, data in row:
                key = self.rt.data["keys"].get(data[2:])
                if key is not None:
                    key["msg"] = mid
        return mid

    def btn(self, label: str, act: str, job_id: str, **extra):
        return (label, "k:" + self.rt.new_key({"act": act, "job": job_id, **extra}))

    @staticmethod
    def once(st: dict, key: str) -> bool:
        if key in st["notified"]:
            return False
        st["notified"].append(key)
        st["notified"] = st["notified"][-80:]
        return True

    def alert_once(self, key: str, text: str, hours: int = 24 * 7) -> None:
        """Warnings that are not about one job (bad files, missing secrets)."""
        prev = self.rt.data["alerts"].get(key)
        if prev and self.now - util.parse_time(prev["at"]) < dt.timedelta(hours=hours):
            return
        if self.say(text):
            self.rt.data["alerts"][key] = {"at": util.iso(self.now)}

    def log(self, st: dict, text: str) -> None:
        text = util.scrub(text)
        st["log"].append(f"{util.iso(self.now)} {text}")
        print(f"[{st['id']}] {text}", flush=True)

    def get_st(self, job_id: str):
        return self.st.get(job_id) or self.others.get(job_id)

    def flush(self, st: dict, force=False) -> None:
        snap = util.content_hash({"post": st})
        if force or snap != self.saved.get(st["id"]):
            save_status_dict(st)
            self.saved[st["id"]] = util.content_hash({"post": st})

    @staticmethod
    def title(st_or_job) -> str:
        t = st_or_job.title if hasattr(st_or_job, "title") else (st_or_job.get("title") or st_or_job.get("id"))
        return f"<b>{e(util.short(t, 90))}</b>"

    def fb_page(self, st: dict, job=None) -> str:
        return st.get("fb_page") or (job.page if job else st.get("page", ""))

    def known_posts(self, but: str) -> set:
        """Facebook post ids of the other jobs in the queue, so two jobs with the same text never share a post.
        (Posts of jobs that left the queue are not excluded: a renamed job should find its old post.)"""
        out = set()
        for st in self.st.values():
            if st["id"] != but:
                out.update(x for x in (st.get("post_id"), st.get("object_id")) if x)
        return out

    # ------------------------------------------------------------------ main
    def run(self) -> int:
        try:
            if config.RESET_EXAMPLES:
                shutil.rmtree(config.STATUS_DIR, ignore_errors=True)
                print("reset example results", flush=True)
            self.jobs, bad = load_jobs(self.now)
            for job in self.jobs:
                self.by_id[job.id] = job
                st = load_status(job)
                self.saved[job.id] = util.content_hash({"post": st})  # before the updates below, so they get saved
                st.update(page=job.page, title=job.title, file=job.file, kind=job.id.rsplit("-", 1)[-1])
                if job.angle:
                    st["angle"] = job.angle
                if config.EXAMPLES:
                    st.setdefault("base_time", job.data.get("_base_time"))
                self.st[job.id] = st
            for st in other_statuses(set(self.by_id)):
                self.others[st["id"]] = st
                self.saved[st["id"]] = util.content_hash({"post": st})
            print(f"{util.iso(self.now)} mode={config.MODE} jobs={len(self.jobs)}", flush=True)
            self.read_telegram()
            self.bad_files(bad)
            order = sorted(self.jobs, key=lambda j: (j.publish_at or self.now, not j.post))
            for job in order:
                st = self.st[job.id]
                try:
                    self.step(job, st)
                    self.tidy_request(job, st)
                    self.upgrade_fallbacks(job, st)
                    self.like_comments(job, st)
                except Exception as err:  # one broken job must not stop the others
                    traceback.print_exc()
                    self.crashed = True
                    self.log(st, f"ERROR {type(err).__name__}: {err}")
                    if self.once(st, "crash:" + short_hash(job.hash, type(err).__name__)):
                        self.say(f"⚠️ ระบบสะดุดตอนทำงาน {self.title(job)} ({e(type(err).__name__)})\n"
                                 "จะลองใหม่รอบถัดไป ถ้าเจอซ้ำ ส่งข้อความนี้ให้ Claude ดู", job=job)
                self.flush(st)
            for st in self.others.values():
                if st.get("cancel_requested"):
                    req = st["cancel_requested"]
                    self.user_stop(st, req.get("act", "cancel"), req.get("reply_to"))
            self.orphans()
            self.morning_brief()
            self.queue_check()
            self.podcast_srt_ask()
            self.daily_summary()
            self.weekly_report()
        except Exception:
            traceback.print_exc()
            self.crashed = True
        finally:
            for st in list(self.st.values()) + list(self.others.values()):
                try:
                    self.flush(st)
                except Exception:
                    traceback.print_exc()
            self.rt.save()
        if self.tg_broken:
            print("Telegram did not work this run (check TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)", flush=True)
        return 1 if (self.crashed or self.tg_broken) else 0

    # ------------------------------------------------------------------ Telegram in
    def mine(self, chat: dict, sender: dict) -> bool:
        chat_id = str((chat or {}).get("id", ""))
        if not config.TG_CHAT or chat_id != str(config.TG_CHAT):
            return False
        if not chat_id.startswith("-"):  # a private chat: the sender must be the owner too
            return str((sender or {}).get("id", chat_id)) == chat_id
        return True

    def read_telegram(self) -> None:
        if not self.tg.ready:
            # setup not finished (no Telegram secrets yet): nothing can reach the owner
            print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set yet", flush=True)
            return
        pending = []
        for item in self.rt.take_deferred():
            u, at = item["update"], util.parse_time(item.get("at")) or self.now
            data = str((u.get("callback_query") or {}).get("data") or "")
            act = (self.rt.data["keys"].get(data[2:]) or {}).get("act") if data.startswith("k:") else None
            if act in ("now", "pick") and self.now - at > dt.timedelta(hours=3):
                self.say("ปุ่มที่กดไว้ตอนโหมดทดลองนานเกิน 3 ชม. แล้ว ระบบไม่ทำตาม ถ้ายังต้องการ บอก Claude ได้")
                continue
            pending.append(u)
        try:
            fresh = self.tg.updates(int(self.rt.data["tg_offset"]))
        except TGError as err:
            print("telegram:", util.scrub(err), flush=True)
            self.tg_broken = True
            fresh = []
        for u in fresh:
            self.rt.data["tg_offset"] = max(int(self.rt.data["tg_offset"]), int(u["update_id"]) + 1)
        kinds = [("button" if "callback_query" in u else "message" if "message" in u else "other") for u in fresh]
        print(f"telegram: {len(fresh)} new updates {kinds}", flush=True)
        for u in pending + fresh:
            try:
                if "callback_query" in u:
                    self.on_button(u)
                elif "message" in u:
                    self.on_message(u)
            except Exception:
                traceback.print_exc()
                self.crashed = True

    def other_mode(self, mode: str, update: dict, reply_to) -> bool:
        """True when the update belongs to another mode; it is kept for a run in that mode."""
        if not mode or mode == config.MODE:
            return False
        self.rt.defer(mode, update)
        if mode == "live" and config.MODE == "dry":
            self.say("⏸ ตอนนี้ DRY_RUN เป็น true ระบบเลยยังทำคำสั่งนี้กับโพสต์จริงไม่ได้\n"
                     "จะทำให้ทันทีที่เปลี่ยน DRY_RUN กลับเป็น false ถ้ารีบ ลบหรือแก้เองได้ที่ Meta Business Suite",
                     reply_to=reply_to)
        elif mode == "dry" and config.MODE == "live":
            self.say("ข้อความนี้มาจากช่วงทดลอง (DRY_RUN) ใช้กับโพสต์จริงไม่ได้", reply_to=reply_to)
        return True

    def on_message(self, u: dict) -> None:
        m = u["message"]
        if not self.mine(m.get("chat"), m.get("from")):
            return
        mid = m.get("message_id")
        doc = m.get("document") or {}
        file_id = None
        if m.get("photo"):
            file_id = m["photo"][-1]["file_id"]  # the largest size is last
        elif str(doc.get("mime_type", "")).startswith("image/"):
            file_id = doc.get("file_id")
        text = (m.get("text") or "").strip()
        focus = media.parse_zoom(m.get("caption") or "") if file_id else None
        if file_id:
            ref = self.rt.lookup((m.get("reply_to_message") or {}).get("message_id"))
            if ref:
                if self.other_mode(ref.get("mode"), u, mid):
                    return
                self.attach(ref["job"], file_id, mid, focus)
                return
            waiting = [j for j in self.jobs if self.st[j.id]["state"] in ("wait_image", "ask_late")
                       and j.mode == "upload" and not self.st[j.id].get("image")]
            if len(waiting) == 1:
                self.attach(waiting[0].id, file_id, mid, focus)
            elif waiting:
                rows = [[self.btn(util.short(f"{util.th_time(j.publish_at)} {j.title}", 40), "pick", j.id,
                                  file=file_id, img_msg=mid, focus=focus)] for j in waiting[:8]]
                self.say("ภาพนี้ของโพสต์ไหน เลือกได้เลย", rows, reply_to=mid)
            else:
                self.say("ได้ภาพแล้ว แต่ไม่รู้ว่าเป็นของโพสต์ไหน\n"
                         "กด <b>ตอบกลับ (Reply)</b> ที่ข้อความขอภาพหรือภาพตัวอย่างของโพสต์นั้น แล้วส่งภาพอีกครั้ง",
                         reply_to=mid)
            return
        if doc:
            self.say("รับได้แค่ไฟล์ภาพ (jpg / png / webp)", reply_to=mid)
            return
        rid = (m.get("reply_to_message") or {}).get("message_id")
        if rid and text and media.parse_zoom(text) and self.rezoom(rid, media.parse_zoom(text), mid):
            return
        if rid and text and self.typed_button(u, m, rid, text):
            return
        low = text.lower()
        if low.startswith("/status") or text in ("สถานะ", "งาน"):
            self.say(self.overview(), reply_to=mid)
        elif low.startswith("/report") or text.replace(" ", "") in ("รายงาน", "รายงานยอด", "ยอด"):
            self.want_report = mid or True
        elif low.startswith("/pending") or text.replace(" ", "") in ("ค้างภาพ", "ค้าง", "ภาพค้าง", "ค้างส่งภาพ"):
            self.list_pending(mid)
        elif low.startswith("/start") or low.startswith("/help") or text == "วิธีใช้":
            self.say(HELP, reply_to=mid)

    def rezoom(self, rid, focus: dict, mid) -> bool:
        """Owner replies "ซูม ขวา" (or "ไม่ซูม") to a request or preview: crop the same photo again (owner, 25 Dec 2026)."""
        ref = self.rt.lookup(rid)
        job = self.by_id.get((ref or {}).get("job", ""))
        st = self.st.get(job.id) if job else None
        if not job or not st or not job.post:
            return False
        if st["state"] in ("live", "done"):
            self.say(f"{self.title(job)} ขึ้นเพจไปแล้ว ครอปใหม่ไม่ได้", reply_to=mid)
            return True
        if job.mode == "upload" and not st.get("image"):
            st["zoom"] = focus
            self.say("🔍 จำจุดซูมไว้แล้ว ส่งภาพมาได้เลย (ตอบกลับข้อความขอภาพ)", reply_to=mid)
            return True
        st["zoom"] = focus
        if st.get("image"):
            st["image"].pop("focus", None)
        if st["state"] == "scheduled":
            st["replace"] = True
        st["fresh_image"] = True
        self.log(st, f"owner re-zoom {focus}")
        self.say("🔍 รับแล้ว บอทจะครอปภาพใหม่และส่งภาพตัวอย่างมาให้ในรอบถัดไป (ราว 30 นาที)", reply_to=mid, job=job)
        return True

    TYPED = {"now": ("โพสต์เลย", "โพสต์", "post"), "skip": ("ข้าม", "skip"), "cancel": ("ยกเลิก", "cancel"),
             "srt_done": ("ได้ตาราง", "ได้ตารางภาพแล้ว", "ได้แล้ว", "done"), "undo": ("เอากลับ", "undo")}

    def typed_button(self, u: dict, m: dict, rid, text: str) -> bool:
        """Owner replies to a bot message with a word instead of pressing its button (buttons can fail to arrive)."""
        t = text.replace(" ", "").lower()
        acts = [a for a, words in self.TYPED.items() if any(t.startswith(w.replace(" ", "")) for w in words)]
        if not acts:
            return False
        keys = [k for k, v in self.rt.data["keys"].items() if str(v.get("msg")) == str(rid) and v.get("act") in acts]
        if not keys:
            self.say("ข้อความนั้นไม่มีปุ่มนี้ที่ยังใช้ได้ (อาจทำไปแล้ว)", reply_to=m.get("message_id"))
            return True
        print(f"typed button: {acts} on msg {rid}", flush=True)
        self.on_button({"callback_query": {"id": "", "data": "k:" + keys[0], "from": m.get("from"),
                                           "message": {"message_id": rid, "chat": m.get("chat")}}})
        return True

    def on_button(self, u: dict) -> None:
        q = u["callback_query"]
        msg = q.get("message") or {}
        if not self.mine(msg.get("chat"), q.get("from")):
            self.tg.answer(q.get("id", ""))
            return
        data = str(q.get("data") or "")
        key = data[2:] if data.startswith("k:") else ""
        payload = self.rt.data["keys"].get(key)
        msg_id = msg.get("message_id")
        if not payload or (payload.get("msg") and msg_id and str(payload["msg"]) != str(msg_id)):
            print(f"button refused: key known={bool(payload)} key_msg={(payload or {}).get('msg')} pressed_msg={msg_id}", flush=True)
            self.tg.answer(q.get("id", ""), "ปุ่มนี้หมดอายุแล้ว")
            if q.get("id") == "":  # typed fallback: tell the owner, since there is no toast
                self.say("ข้อความนั้นไม่มีปุ่มที่ใช้ได้แล้ว", reply_to=msg_id)
            return
        if self.other_mode(payload.get("mode"), u, msg_id):
            self.tg.answer(q.get("id", ""), "รับแล้ว")
            return
        self.tg.answer(q.get("id", ""), "รับแล้ว")
        self.rt.data["keys"].pop(key, None)
        if msg_id:
            self.tg.clear_buttons(msg_id)
        act = payload.get("act")
        job_id = payload.get("job")
        job = self.by_id.get(job_id)
        st = self.get_st(job_id)
        if st is None:
            self.say("งานนี้ไม่อยู่ในคิวแล้ว", reply_to=msg_id)
            return
        if act in ("cancel", "skip"):
            self.user_stop(st, act, msg_id)
        elif act == "undo":
            if st["state"] in ("cancelled", "skipped") and st.get("by_user") and job is not None:
                st.update(state="new", by_user=False, object_id="", post_id="", publish_ts=None)
                st.pop("cancel_requested", None)
                self.log(st, "brought back by user")
                self.say(f"↩️ เอา {self.title(st)} กลับมาแล้ว ระบบจะทำต่อให้", reply_to=msg_id, job_id=job_id)
            else:
                self.say("ทำไม่ได้แล้ว งานนี้เปลี่ยนสถานะไปแล้ว หรือไฟล์ไม่อยู่ในคิว", reply_to=msg_id)
        elif act == "now":
            st["allow_late"] = True
            if st["state"] in ("ask_late", "missed"):
                st["state"] = "new"
            self.log(st, "user said post now")
        elif act == "pick":
            self.attach(job_id, payload.get("file"), payload.get("img_msg"), payload.get("focus"))
        elif act == "srt_done":
            self.close_srt_ask(job_id, "✅ ได้ตารางภาพ PODCAST แล้ว")
        elif act == "answer":
            st.update(answer=payload.get("choice", ""), answer_at=util.iso(self.now), state="done")
            self.log(st, f"owner answered: {payload.get('choice', '')}")
            self.say(f"✅ รับทราบ: {e(payload.get('choice', ''))}\nClaude จะจัดการให้ในรอบเข้าคิวถัดไป", reply_to=msg_id)

    def attach(self, job_id: str, file_id: str, msg_id, focus=None) -> None:
        job = self.by_id.get(job_id)
        st = self.st.get(job_id)
        if job is None or st is None:
            self.say("งานของข้อความนั้นไม่อยู่ในคิวแล้ว ภาพนี้ไม่ได้ใช้", reply_to=msg_id)
            return
        state = st["state"]
        if not job.post:  # a cover for a clip the owner posts by hand
            if state == "cancelled":
                self.say(f"{self.title(job)} ยกเลิกไปแล้ว ยังไม่ได้ใช้ภาพนี้", reply_to=msg_id)
                return
            st["image"] = {"file_id": file_id, "msg": msg_id, "at": util.iso(self.now)}
            th = st.setdefault("thumb", {})
            th.pop("done", None); th["tries"] = 0
            self.log(st, f"clip cover from telegram msg {msg_id}")
            self.say(f"✅ ได้ภาพปก{e(job.clip_label)}แล้ว พอคลิปขึ้นเพจ บอทจะตั้งเป็นหน้าปกให้", reply_to=msg_id, job=job)
            return
        if state in ("live", "done"):
            self.say(f"{self.title(job)} ขึ้นเพจไปแล้ว เปลี่ยนภาพให้ไม่ได้\nถ้าจะเปลี่ยน ต้องแก้เองที่เพจ", reply_to=msg_id)
            return
        if state in ("cancelled", "skipped", "moved"):
            buttons = [[self.btn("↩️ เอากลับมา", "undo", job.id)]] if st.get("by_user") else None
            self.say(f"{self.title(job)} {STATE_TH[state]}ไปแล้ว ยังไม่ได้ใช้ภาพนี้", buttons, reply_to=msg_id, job=job)
            return
        if state == "scheduled":
            st["replace"] = True
        if state in ("missed", "failed"):
            st["state"], st["attempts"] = "new", 0
        st["image"] = {"file_id": file_id, "msg": msg_id, "at": util.iso(self.now)}
        if focus:
            st["image"]["focus"] = focus
        st["fresh_image"] = True
        self.log(st, f"image from telegram msg {msg_id}" + (f" zoom {focus}" if focus else ""))

    # ------------------------------------------------------------------ taking a scheduled post back
    def locate(self, st: dict):
        """Find this status's post in the page's lists by its exact text and time.
        Returns {post_id, scheduled_ts, link} or None (both lists read and it is in neither). Raises FBError."""
        fb = self.fb(self.fb_page(st))
        exclude = self.known_posts(st["id"])
        if not st.get("msg_norm"):
            raise FBError("ไม่มีข้อความของโพสต์ไว้เทียบ")
        planned = st.get("publish_ts")
        if not planned:
            posted = util.parse_time(st.get("live_at") or st.get("posted_at")) or self.now
            planned = int(posted.timestamp())
        return fb.find_post(st["msg_norm"], planned, exclude)

    def resolve_post_id(self, st: dict) -> str:
        if st.get("post_id") or st.get("dry") or not st.get("object_id"):
            return st.get("post_id") or ""
        try:
            pid = self.fb(self.fb_page(st)).photo_post_id(st["object_id"])
            if not pid and st.get("msg_norm"):
                found = self.locate(st)
                pid = found["post_id"] if found else ""
        except FBError as err:
            self.log(st, f"could not find the post id: {err}")
            return ""
        if pid:
            st["post_id"] = pid
        return pid

    def gone_from_page(self, st: dict):
        """After Facebook said 'does not exist' (which can also mean 'no permission'): check the page's lists.
        Returns None if confirmed gone, else the found post. Raises FBError if the lists cannot be read."""
        return self.locate(st)

    def take_back(self, st: dict) -> str:
        """Pull a scheduled post off Facebook. Returns removed / live / later (try again) / too_late.
        'removed' is only returned after a delete worked or the page's own lists confirm the post is gone."""
        if st.get("dry") or not (st.get("post_id") or st.get("object_id")):
            st.update(object_id="", post_id="", publish_ts=None)
            return "removed"
        ts = st.get("publish_ts")
        if ts and util.now().timestamp() >= ts - config.TAKE_BACK_BEFORE_MIN * 60:
            return "too_late"
        fb = self.fb(self.fb_page(st))
        pid = self.resolve_post_id(st)
        info = None
        if pid:
            try:
                info = fb.post_info(pid)
            except FBError as err:
                if not err.gone:
                    self.log(st, f"could not check the post before taking it back: {err}")
                    return "later"
        if info is None:  # no post id yet, or "does not exist": ask the page's lists
            try:
                found = self.gone_from_page(st)
            except FBError as err:
                self.log(st, f"could not check the page before taking the post back: {err}")
                return "later"
            if found is None:
                # not in the lists (they may not show every scheduled photo): delete what we know of anyway;
                # only when every known id is gone as well is the post really gone
                last, deleted = None, False
                for oid in [x for x in (pid, st.get("object_id")) if x]:
                    try:
                        fb.delete(oid)
                        deleted = True
                        break
                    except FBError as err:
                        if not err.gone:
                            last = err
                if last is not None and not deleted:
                    self.log(st, f"could not delete scheduled post: {last}")
                    return "later"
                self.log(st, "scheduled post taken back" if deleted else "scheduled post is no longer on the page")
                if deleted:
                    st["removed_ids"] = (st.get("removed_ids", []) + [x for x in (pid, st.get("object_id")) if x])[-10:]
                st.update(object_id="", post_id="", publish_ts=None)
                return "removed"
            pid = found["post_id"]
            st["post_id"] = pid
            info = {"published": found["scheduled_ts"] is None, "link": found.get("link", "")}
        if info["published"] is not False:
            if info["published"]:
                st.update(state="live", link=info.get("link", ""), live_at=util.iso(self.now))
                self.log(st, "already live, not taken back")
                return "live"
            return "later"
        last = None
        for oid in [x for x in (pid, st.get("object_id")) if x]:
            try:
                fb.delete(oid)
                self.log(st, "scheduled post taken back")
                st["removed_ids"] = (st.get("removed_ids", []) + [x for x in (pid, st.get("object_id")) if x])[-10:]
                st.update(object_id="", post_id="", publish_ts=None)
                return "removed"
            except FBError as err:
                last = err
        self.log(st, f"could not delete scheduled post: {last}")
        return "later"

    def user_stop(self, st: dict, act: str, reply_to=None) -> None:
        """Cancel/skip pressed on Telegram. Always answers. Retries every run until Facebook confirms."""
        word = "ยกเลิก" if act == "cancel" else "ข้าม"
        state = st["state"]
        if state in ("live", "done"):
            self.say(f"{self.title(st)} ขึ้นเพจไปแล้ว {word}ไม่ได้ ถ้าจะลบ ลบเองที่เพจ", reply_to=reply_to)
            st.pop("cancel_requested", None)
            return
        if state in FINAL_STATES:
            self.say(f"{self.title(st)} {STATE_TH[state]}ไปแล้ว", reply_to=reply_to)
            st.pop("cancel_requested", None)
            return
        if state == "scheduled":
            if st["id"] in self.stop_tried:
                return
            self.stop_tried.add(st["id"])
            outcome = self.take_back(st)
            if outcome == "live":
                self.say(f"⚠️ {word} {self.title(st)} ไม่ทัน โพสต์ขึ้นเพจไปแล้ว ถ้าจะลบ ลบเองที่เพจ", reply_to=reply_to)
                st.pop("cancel_requested", None)
                return
            if outcome == "too_late":
                self.say(f"⚠️ {word} {self.title(st)} ไม่ทัน เหลือไม่ถึง {config.TAKE_BACK_BEFORE_MIN} นาทีก่อนโพสต์\n"
                         "ถ้าจะลบ ลบเองที่เพจหลังโพสต์ขึ้น", reply_to=reply_to)
                st.pop("cancel_requested", None)
                return
            if outcome == "later":
                first = not st.get("cancel_requested")
                st["cancel_requested"] = {"act": act, "reply_to": reply_to}
                if first:
                    self.say(f"⏳ กำลัง{word} {self.title(st)} แต่ Facebook ยังไม่ตอบ จะลองใหม่ทุกรอบจนสำเร็จ\n"
                             "ถ้ารีบ ลบเองได้ที่ Meta Business Suite → โพสต์ที่ตั้งเวลาไว้", reply_to=reply_to)
                return
        st.pop("cancel_requested", None)
        st.update(state="cancelled" if act == "cancel" else "skipped", by_user=True)
        self.log(st, f"{act} by user")
        self.say(f"🗑 {word} {self.title(st)} แล้ว", [[self.btn("↩️ เอากลับมา", "undo", st["id"])]],
                 reply_to=reply_to, job_id=st["id"])

    # ------------------------------------------------------------------ files that went missing or broke
    def bad_files(self, bad: list[tuple[str, str]]) -> None:
        by_file = {}
        for st in self.others.values():
            if st.get("file"):
                by_file[st["file"]] = st
        for file, problem in bad:
            print("file problem:", file, problem, flush=True)
            self.alert_once("file:" + short_hash(file, problem), f"⚠️ ไฟล์งานมีปัญหา ข้ามไฟล์นี้ก่อน\n{e(file)}: {e(problem)}")
            st = by_file.get(file)
            if st and st["state"] == "scheduled":
                # the file was fine when scheduled and is broken now: hold the post until it is fixed
                outcome = self.take_back(st)
                if outcome == "removed":
                    st["state"] = "new"
                    self.log(st, "file broke, scheduled post held back")
                    self.say(f"⏸ ไฟล์ของ {self.title(st)} เสีย เลยถอนโพสต์ตั้งเวลาไว้ก่อน แก้ไฟล์แล้วระบบจะตั้งใหม่ให้",
                             job_id=st["id"])
                elif outcome == "too_late" and self.once(st, "brokenlate"):
                    self.say(f"⚠️ ไฟล์ของ {self.title(st)} เสีย แต่ใกล้เวลาโพสต์เกินไป โพสต์เดิมจะขึ้นตามเวลา",
                             job_id=st["id"])

    def orphans(self) -> None:
        """A scheduled post whose job file disappeared: ask the owner, never delete on our own."""
        queue_files = {util.rel(p) for p in config.QUEUE_DIR.rglob("*.json")} if config.QUEUE_DIR.exists() else set()
        for st in self.others.values():
            if st["state"] != "scheduled" or st.get("file") in queue_files:
                continue
            if st.get("dry"):
                st["state"] = "cancelled"
                continue
            if self.once(st, "orphan"):
                when = util.th_time(dt.datetime.fromtimestamp(st["publish_ts"], config.TZ)) if st.get("publish_ts") else "-"
                self.say(f"⚠️ ไม่เจอไฟล์งาน {self.title(st)} ในคิวแล้ว แต่ยังมีโพสต์ตั้งเวลาไว้ {when}\n"
                         "ถ้ายังต้องการ ไม่ต้องทำอะไร ถ้าไม่ต้องการ กด 🗑",
                         [[self.btn("🗑 ถอนโพสต์นี้", "cancel", st["id"])]], job_id=st["id"])

    # ------------------------------------------------------------------ one job, one step
    def step(self, job, st: dict) -> None:
        if st.get("cancel_requested"):
            req = st["cancel_requested"]
            self.user_stop(st, req.get("act", "cancel"), req.get("reply_to"))
            if st["state"] in FINAL_STATES or st.get("cancel_requested"):
                return
        if not job.post:
            self.step_comment_job(job, st)
            return
        if job.flag == "cancel":
            self.cancel_from_file(job, st)
            return
        state = st["state"]
        if state == "cancelled" and not st.get("by_user"):
            st["state"] = state = "new"  # the file was switched back from cancel
            self.log(st, "file no longer says cancel")
        if state in ("cancelled", "skipped", "moved"):
            return
        if state in ("missed", "failed"):
            if st.get("last_hash") and st["last_hash"] != job.hash:
                st.update(state="new", attempts=0)
                state = "new"
                self.log(st, "file changed, trying again")
            else:
                return
        st["last_hash"] = job.hash
        if state in ("live", "done"):
            if st.get("hash") and st["hash"] != job.hash and self.once(st, "edited:" + job.hash):
                self.say(f"✏️ ไฟล์ของ {self.title(job)} ถูกแก้หลังโพสต์ขึ้นแล้ว\n"
                         "ระบบไม่แก้โพสต์ที่ขึ้นไปแล้ว ถ้าต้องแก้ ให้แก้เองที่เพจ", job=job)
            self.after_live(job, st)
            return
        if state == "scheduled":
            self.step_scheduled(job, st)
            return
        if job.flag == "hold":
            if self.once(st, "hold:" + job.hash):
                self.log(st, "on hold")
            return
        if job.mode == "upload" and not st.get("image"):
            self.wait_for_image(job, st)
            return
        self.go(job, st)

    def step_scheduled(self, job, st: dict) -> None:
        changed = st.get("hash") != job.hash or st.get("replace")
        if job.flag == "hold":
            outcome = self.take_back(st)
            if outcome == "removed":
                st["state"] = "new"
                self.log(st, "on hold, scheduled post taken back")
                self.say(f"⏸ พัก {self.title(job)} ไว้ก่อน (ถอนโพสต์ตั้งเวลาออกแล้ว)", job=job)
            elif outcome == "live":
                self.after_live(job, st)
            else:
                if outcome == "too_late" and self.once(st, "holdlate:" + job.hash):
                    self.say(f"⚠️ สั่งพัก {self.title(job)} ไม่ทัน ใกล้เวลาโพสต์เกินไป โพสต์จะขึ้นตามเวลา", job=job)
                self.check_live(job, st)
                if st["state"] == "live":
                    self.after_live(job, st)
            return
        if not changed:
            self.check_live(job, st)
            if st["state"] == "live":
                self.after_live(job, st)
            return
        ts = st.get("publish_ts")
        if ts and util.now().timestamp() >= ts - config.TAKE_BACK_BEFORE_MIN * 60:
            if self.once(st, "edited:" + job.hash):
                self.say(f"⚠️ {self.title(job)} ถูกแก้ตอนใกล้เวลาโพสต์เกินไป โพสต์เดิมจะขึ้นตามเวลา\n"
                         "ถ้าต้องแก้ ให้แก้เองที่เพจหลังโพสต์ขึ้น", job=job)
            st.pop("replace", None)
            self.check_live(job, st)
            if st["state"] == "live":
                self.after_live(job, st)
            return
        self.go(job, st, replacing=True)

    def cancel_from_file(self, job, st: dict) -> None:
        state = st["state"]
        if state in ("cancelled", "moved"):
            return
        if state in ("live", "done"):
            if self.once(st, "cancel_live"):
                self.say(f"⚠️ ไฟล์สั่งยกเลิก {self.title(job)} แต่โพสต์ขึ้นไปแล้ว ถ้าจะลบ ลบเองที่เพจ", job=job)
            return
        if state == "scheduled":
            outcome = self.take_back(st)
            if outcome == "live":
                self.cancel_from_file(job, st)
                return
            if outcome == "too_late":
                if self.once(st, "cancellate"):
                    self.say(f"⚠️ ไฟล์สั่งยกเลิก {self.title(job)} ตอนใกล้เวลาเกินไป โพสต์จะขึ้นตามเวลา", job=job)
                self.check_live(job, st)
                return
            if outcome == "later":
                if self.once(st, "cancelwait"):
                    self.say(f"⏳ กำลังยกเลิก {self.title(job)} ตามไฟล์งาน Facebook ยังไม่ตอบ จะลองใหม่ทุกรอบ", job=job)
                return
        told = bool(st.get("request_msg") or st.get("preview_msg"))
        st.update(state="cancelled", by_user=False)
        self.log(st, "cancelled in file")
        if told:
            self.say(f"🗑 ยกเลิก {self.title(job)} แล้ว (สั่งในไฟล์งาน)", job=job)

    # ---------------- waiting for a photo made by hand
    def wait_for_image(self, job, st: dict) -> None:
        give_up_at = job.publish_at + dt.timedelta(hours=config.WAIT_IMAGE_UNTIL_HOURS)
        req_hash = short_hash(job.prompt, job.tool, job.tool_note)
        if self.now > give_up_at and not st.get("request_msg"):
            st["state"] = "missed"
            self.log(st, "came in too late, never asked for the image")
            self.say(f"❌ งาน {self.title(job)} เข้าคิวช้าเกินไป (เลยเวลาโพสต์นานแล้ว) ข้ามไป", job=job)
            return
        st["state"] = "wait_image"
        if st.get("request_hash") != req_hash:
            self.request_image(job, st, again=bool(st.get("request_msg")))
            if st.get("request_hash") == req_hash:
                return
        lead = job.publish_at - self.now
        key_t = util.iso(job.publish_at)
        reply_to = st.get("request_msg")
        asked_at = util.parse_time(st.get("request_at")) or self.now
        if (MIN * 0 < lead <= MIN * config.REMIND_BEFORE_MIN and self.now - asked_at >= MIN * 30
                and self.once(st, "remind:" + key_t)):
            mins = max(1, int(lead.total_seconds() // 60))
            self.say(f"⏰ อีก {mins} นาทีถึงเวลาโพสต์ {self.title(job)} ยังไม่ได้ภาพ\n"
                     "กด <b>ตอบกลับ</b> ข้อความขอภาพ แล้วแนบภาพ",
                     [[self.btn("⏭ ข้ามโพสต์นี้", "skip", job.id)]], reply_to=reply_to, job=job, kind="remind")
        if lead <= MIN * 0 and self.now <= give_up_at and self.once(st, "late:" + key_t):
            self.say(f"⌛ เลยเวลาโพสต์ {self.title(job)} แล้ว ยังส่งภาพได้ถึง {util.th_time(give_up_at)}\n"
                     "ถ้าส่งช้ากว่าเวลาเกิน 1 ชม. ระบบจะถามก่อนโพสต์",
                     [[self.btn("⏭ ข้ามโพสต์นี้", "skip", job.id)]], reply_to=reply_to, job=job, kind="late")
        if self.now > give_up_at:
            st["state"] = "missed"
            self.log(st, "no image in time")
            self.say(f"❌ ไม่ได้ภาพของ {self.title(job)} ทันเวลา ข้ามโพสต์นี้ไปแล้ว\n"
                     "ถ้ายังอยากโพสต์ ตอบกลับข้อความนี้ด้วยภาพ ระบบจะถามก่อนโพสต์", job=job, kind="missed")

    def request_image(self, job, st: dict, again=False) -> None:
        tool = TOOLS.get(job.tool.lower(), job.tool or "ChatGPT")
        deadline = job.publish_at - MIN * config.REPLY_BY_MIN
        head = [f"🎨 <b>ขอภาพ</b>{' (แก้ prompt แล้ว)' if again else ''} · {e(job.page_name)}",
                self.title(job),
                f"โพสต์ {util.th_time(job.publish_at)} · ส่งภาพก่อน {deadline:%H:%M} น.",
                f"ทำใน <b>{e(tool)}</b>" + (f" · {e(job.tool_note)}" if job.tool_note else "")]
        if job.template != "none":
            head.append("ระบบจะวางตัวหนังสือบนภาพให้เอง")
            head.append("🔍 ถ้าของในภาพเล็ก ใส่คำบรรยายตอนส่งภาพ เช่น <b>ซูม ล่างขวา</b> หรือ <b>ซูมกลาง 3 เท่า</b> บอทจะครอปเข้าไปให้")
        if job.ref_url:
            head.append("📎 <b>แนบภาพจริงที่บอทส่งตามมาใต้ข้อความนี้</b> ไปพร้อม prompt")
        tail = "👉 ทำเสร็จแล้ว กด <b>ตอบกลับ (Reply)</b> ข้อความนี้ แล้วแนบภาพ (ส่งแบบไฟล์จะชัดกว่า)"
        prompt_block = f"<b>Prompt</b> (แตะกล่องเพื่อคัดลอก)\n<pre>{e(job.prompt)}</pre>" if job.prompt else ""
        buttons = [[self.btn("⏭ ข้ามโพสต์นี้", "skip", job.id)]]
        text = "\n".join(head) + ("\n\n" + prompt_block if prompt_block else "") + "\n\n" + tail
        if util.len16(text) <= 3900:
            mid = self.say(text, buttons, job=job, kind="request")
        else:  # very long prompt: header first, then the prompt in pieces
            mid = self.say("\n".join(head) + "\n\n" + tail, buttons, job=job, kind="request")
            chunk = 3000
            for i in range(0, len(job.prompt), chunk):
                self.say(f"<pre>{e(job.prompt[i:i + chunk])}</pre>", reply_to=mid, job=job, kind="request")
        if mid and job.ref_url:
            self.send_ref(job, mid)
        if mid:
            old = st.get("request_msg")
            if old and str(old) != str(mid) and st.get("request_open"):
                self.close_request(job, st, "✏️ แก้ prompt แล้ว ใช้ข้อความขอภาพอันใหม่ด้านล่าง")
            st["request_msg"] = mid
            st["request_open"] = True
            self.tg.pin(mid)
            st["request_at"] = util.iso(self.now)
            st["request_hash"] = short_hash(job.prompt, job.tool, job.tool_note) + ("" if not job.ref_url else short_hash(job.ref_url))
            self.log(st, "asked for the image")

    def send_ref(self, job, mid) -> None:
        """The real photo for the owner to attach in the image AI, as a file under the request."""
        try:
            data = media.download(job.ref_url)
            name = "ภาพจริง" + (".png" if data[:4] == b"\x89PNG" else ".jpg")
            self.tg.send_file(data, name, "📎 ภาพจริงสำหรับแนบไปพร้อม prompt (กดบันทึกแล้วแนบในแชตทำภาพ)", reply_to=mid)
        except Exception as err:  # a missing photo must never stop the request itself
            self.say("📎 ส่งไฟล์ภาพจริงไม่ได้ เปิดลิงก์นี้แล้วบันทึกภาพเอง:\n" + e(job.ref_url), reply_to=mid, job=job, kind="request")
            print(f"ref photo for {job.id} not sent: {type(err).__name__}")

    def close_request(self, job, st: dict, note: str) -> None:
        """Shrink an answered request to one line and unpin it, so only open requests stand out."""
        mid = st.get("request_msg")
        st["request_open"] = False
        if not mid:
            return
        when = job.publish_at or job.clip_at
        self.tg.edit(mid, f"{note} · {e(job.page_name)}\n{self.title(job)}" + (f" ({util.th_time(when)})" if when else ""))
        self.tg.unpin(mid)
        self.log(st, f"request closed: {note}")

    def tidy_request(self, job, st: dict) -> None:
        if "request_open" not in st and st.get("request_msg"):  # asked before this feature existed
            when = job.publish_at or job.clip_at
            recent = bool(when) and self.now - when < dt.timedelta(days=2)
            st["request_open"] = bool(recent)
            if recent and not st.get("image") and st["state"] in ("wait_image", "new"):
                self.tg.pin(st["request_msg"])
        if not st.get("request_open"):
            return
        state = st["state"]
        if not job.post and job.mode != "upload" and not st.get("image") and state != "cancelled":
            self.close_request(job, st, "🤖 ไม่ต้องส่งภาพแล้ว บอททำหน้าปกให้เอง")
            return
        if not job.post and not st.get("image") and state != "cancelled":
            return  # a clip cover request stays open until the picture comes, whatever the comments do
        if st.get("image"):
            note = "✅ ได้ภาพแล้ว"
        elif state in ("cancelled", "skipped", "moved", "missed", "live", "done"):
            note = {"cancelled": "🗑 ยกเลิกแล้ว", "skipped": "⏭ ข้ามแล้ว", "moved": "↪️ ย้ายแล้ว",
                    "missed": "❌ ไม่ได้ภาพทันเวลา"}.get(state, "✅ เรียบร้อย")
        else:
            return
        self.close_request(job, st, note)

    def list_pending(self, reply_to) -> None:
        waiting = sorted((j for j in self.jobs if j.mode == "upload" and not self.st[j.id].get("image")
                          and self.st[j.id].get("request_msg")
                          and (self.st[j.id]["state"] in ("wait_image", "ask_late") if j.post
                               else self.st[j.id]["state"] != "cancelled")),
                         key=lambda j: j.publish_at or j.clip_at)
        if not waiting:
            self.say("✅ ไม่มีโพสต์ที่ค้างส่งภาพครับ", reply_to=reply_to)
            return
        self.say(f"📋 ค้างส่งภาพ {len(waiting)} โพสต์ ข้อความด้านล่างแต่ละอันอ้างถึงข้อความขอภาพของโพสต์นั้น\n"
                 "แตะที่ข้อความที่อ้างถึงเพื่อดู prompt หรือกด <b>ตอบกลับ</b> ข้อความด้านล่างแล้วแนบภาพได้เลย",
                 reply_to=reply_to)
        for j in waiting:
            self.say(f"🎨 {e(j.page_name)} · {util.th_time(j.publish_at or j.clip_at)}\n{self.title(j)}",
                     reply_to=self.st[j.id]["request_msg"], job=j, kind="request")

    # ---------------- going to Facebook
    def go(self, job, st: dict, replacing=False) -> None:
        fresh = st.pop("fresh_image", False)
        lead = job.publish_at - util.now()
        if lead > dt.timedelta(days=29):
            if not replacing:
                st["state"] = "ready"
            return
        if lead >= MIN * config.SCHEDULE_MIN_LEAD_MIN:
            when = job.publish_at
        elif lead >= -MIN * config.LATE_GRACE_MIN or st.get("allow_late"):
            when = None  # post right now
        elif replacing:
            when = None  # an edit of a post that should already be out: put the new version out now
        else:
            late_by = self.now - job.publish_at
            if st["state"] == "ask_late" and not fresh:
                if late_by > dt.timedelta(hours=24):
                    st["state"] = "missed"
                    self.log(st, "no answer to the late question")
                return
            if fresh or late_by <= dt.timedelta(hours=config.WAIT_IMAGE_UNTIL_HOURS):
                st["state"] = "ask_late"
                hours, mins = divmod(int(late_by.total_seconds() // 60), 60)
                late_txt = f"{hours} ชม. {mins} นาที" if hours else f"{mins} นาที"
                self.say(f"⌛ {self.title(job)} ({e(job.page_name)}) เลยเวลาโพสต์ {util.th_time(job.publish_at)} "
                         f"มา {late_txt} แล้ว\nจะโพสต์ตอนนี้เลยไหม",
                         [[self.btn("✅ โพสต์เลย", "now", job.id), self.btn("⏭ ข้าม", "skip", job.id)]],
                         job=job, kind="ask")
                self.log(st, "asked whether to post late")
                return
            st["state"] = "missed"
            self.log(st, "too late")
            self.say(f"❌ {self.title(job)} เลยเวลาโพสต์นานเกินไป ข้ามไปแล้ว", job=job)
            return
        jpeg = self.build(job, st, keep_state=replacing)  # the new image first: a bad one never loses the post
        if jpeg is False:
            return
        more = self.build_more(job, st, keep_state=replacing)
        if more is False:
            return
        if replacing:
            outcome = self.take_back(st)
            if outcome == "live":
                self.after_live(job, st)
                return
            if outcome == "too_late":
                if self.once(st, "edited:" + job.hash):
                    self.say(f"⚠️ {self.title(job)} ถูกแก้ตอนใกล้เวลาโพสต์เกินไป โพสต์เดิมจะขึ้นตามเวลา", job=job)
                return
            if outcome == "later":
                if self.once(st, "replacewait:" + job.hash):
                    self.say(f"⏳ {self.title(job)} ถูกแก้ แต่ถอนโพสต์เดิมยังไม่ได้ จะลองใหม่รอบถัดไป", job=job)
                return
            why = "new image" if st.pop("replace", None) else "file changed"
            self.log(st, f"old scheduled post taken back ({why})")
            if why == "file changed" and self.once(st, "resched:" + job.hash):
                self.say(f"✏️ ไฟล์ของ {self.title(job)} ถูกแก้ ตั้งเวลาใหม่ให้", job=job)
            st["state"] = "new"
        self.publish(job, st, jpeg, when, more)

    def build(self, job, st: dict, keep_state=False):
        """Final image bytes, None for a text-only post, or False when it failed (already reported)."""
        if job.mode == "none" and not st.get("image"):
            return None
        try:
            if st.get("image"):
                data = self.tg.download(st["image"]["file_id"])
            else:
                data = media.download(job.url)
            focus = (st.get("image") or {}).get("focus") or st.get("zoom") or job.focus
            if focus:
                data = media.zoom(data, focus)
            jpeg = media.prepare(data, job.template, job.card, job.fit)
        except (MediaError, TGError) as err:
            if not keep_state:
                st["state"] = "ready"
            self.log(st, f"image problem: {err}")
            src = (st.get("image") or {}).get("file_id") or job.url
            if self.once(st, "media:" + short_hash(job.hash, src)):
                extra = "\nหรือส่งภาพมาแทน: กด <b>ตอบกลับ</b> ข้อความนี้แล้วแนบภาพ" if not st.get("image") else ""
                keep = "\nโพสต์เดิมที่ตั้งเวลาไว้ยังอยู่" if keep_state else ""
                self.say(f"⚠️ ทำภาพของ {self.title(job)} ไม่ได้: {e(err)}\nจะลองใหม่รอบถัดไป{keep}{extra}",
                         job=job, kind="media_error")
            return False
        path = config.RENDERED_DIR / f"{job.id}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        return jpeg

    def build_more(self, job, st: dict, keep_state=False):
        """The extra real photos of an album post (image.more), as JPEGs; [] when none, False when one failed."""
        out = []
        for i, url in enumerate(job.more, 2):
            try:
                out.append(media.to_jpeg(media.fit(media.download(url), "original")))
            except MediaError as err:
                if not keep_state:
                    st["state"] = "ready"
                self.log(st, f"extra photo {i} problem: {err}")
                if self.once(st, "media:" + short_hash(job.hash, url)):
                    self.say(f"⚠️ โหลดภาพที่ {i} ของ {self.title(job)} ไม่ได้: {e(err)}\n"
                             "จะลองใหม่รอบถัดไป ถ้ายังไม่ได้ ลบลิงก์ภาพนั้นออกจาก image.more", job=job, kind="media_error")
                return False
        return out

    def adopt(self, job, st: dict, found: dict, when) -> None:
        """Our post is already on the page (lost status, unclear error, renamed job): use it, do not post again."""
        ts = found.get("scheduled_ts")
        st.update(object_id=found["post_id"], post_id=found["post_id"], dry=False, fb_page=job.page,
                  msg_norm=util.norm_text(job.message), publish_ts=ts, link=found.get("link", ""), attempts=0)
        st.pop("unsure", None)
        st.pop("allow_late", None)
        if ts:  # find_post only returns a scheduled post set for this job's time
            st.update(state="scheduled", hash=job.hash)
        else:
            st.update(state="live", hash=job.hash, live_at=util.iso(self.now))
        self.log(st, f"found our post already on the page ({found['post_id']}), not posting again")
        for other in self.others.values():
            if other.get("post_id") == found["post_id"] and other["state"] == "scheduled":
                other["state"] = "moved"
                other["moved_to"] = job.id
        if self.once(st, "adopted:" + found["post_id"]):
            self.say(f"ℹ️ เจอโพสต์ {self.title(job)} บนเพจอยู่แล้ว ระบบใช้อันเดิม ไม่โพสต์ซ้ำ", job=job)

    def publish(self, job, st: dict, jpeg, when, more=None) -> None:
        if when is not None and when - util.now() < MIN * 11:
            when = None  # Facebook needs 10 minutes' notice; a slow run must not fail on that
        ts = int(when.timestamp()) if when else None
        if config.DRY_RUN:
            res = {"object_id": f"dry-{job.id}", "post_id": f"dry-{job.id}"}
        else:
            fb = self.fb(job.page)
            if not fb.ready:
                st["state"] = "ready"
                self.alert_once("secrets:" + job.page,
                                f"⚠️ ยังไม่ได้ใส่ FB_PAGE_ID_{job.page.upper()} / FB_PAGE_TOKEN_{job.page.upper()} "
                                f"ของ {e(job.page_name)} ใน GitHub Secrets โพสต์ของเพจนี้เลยยังไม่ออก", hours=12)
                return
            try:
                found = fb.find_post(job.message, int(job.publish_at.timestamp()), self.known_posts(job.id))
            except FBError as err:
                found = None
                if st.get("unsure"):  # an earlier try may have worked: do not post again blind
                    st["state"] = "ready"
                    self.log(st, f"cannot check the page after an unclear error, waiting: {err}")
                    return
            if found and found["post_id"] not in st.get("removed_ids", []):
                self.adopt(job, st, found, when)
                return
            try:
                res = (fb.create_photo(jpeg, job.message, ts, more) if jpeg
                       else fb.create_text(job.message, ts))
            except FBError as err:
                self.fb_failed(job, st, err)
                return
            if not res["post_id"]:  # a photo without its post id: look it up now (best effort)
                try:
                    found = fb.find_post(job.message, ts or int(util.now().timestamp()), self.known_posts(job.id))
                    if found:
                        res["post_id"] = found["post_id"]
                except FBError:
                    pass
        st.update(state="scheduled" if ts else "live", object_id=res["object_id"], post_id=res["post_id"],
                  hash=job.hash, publish_ts=ts, posted_at=util.iso(self.now), dry=config.DRY_RUN, attempts=0,
                  link="", fb_page=job.page, msg_norm=util.norm_text(job.message))
        st.pop("allow_late", None)
        st.pop("unsure", None)
        if not ts:
            st["live_at"] = util.iso(self.now)
        self.log(st, ("scheduled for " + util.iso(when)) if ts else "posted now")
        self.flush(st, force=True)  # write it down at once
        self.preview(job, st, jpeg, when)
        if not ts:
            self.after_live(job, st)  # posted right now: its comments can go too

    def fb_failed(self, job, st: dict, err: FBError) -> None:
        st["attempts"] = int(st.get("attempts") or 0) + 1
        st["state"] = "ready"
        if err.ambiguous:
            st["unsure"] = True  # next time look on the page first
        st["errors"].append(f"{util.iso(self.now)} {err}")
        self.log(st, f"facebook error: {err}")
        if err.auth:
            self.alert_once("token:" + job.page,
                            f"🔑 token ของ {e(job.page_name)} ใช้ไม่ได้แล้ว (หมดอายุหรือถูกยกเลิก)\n"
                            "ทำขั้น 3.4–3.6 ในคู่มือใหม่ แล้วใส่ token ใหม่ใน GitHub Secrets", hours=12)
        unsure = "\nFacebook ตอบไม่ชัด เช็กที่เพจด้วยว่ามีโพสต์นี้ขึ้นหรือยัง" if err.ambiguous else ""
        if st["attempts"] >= config.MAX_FB_ATTEMPTS:
            st["state"] = "failed"
            self.say(f"❌ โพสต์ {self.title(job)} ไม่สำเร็จ {st['attempts']} ครั้ง หยุดลองแล้ว\n{e(err)}{unsure}", job=job)
        elif self.once(st, "fberr:" + short_hash(job.hash, err.code)):
            self.say(f"⚠️ ส่ง {self.title(job)} ขึ้น Facebook ไม่สำเร็จ จะลองใหม่รอบถัดไป\n{e(err)}", job=job)

    def preview(self, job, st: dict, jpeg, when) -> None:
        head = (f"📅 <b>ตั้งเวลาแล้ว</b> · {e(job.page_name)} · {util.th_time(when)}" if when
                else f"✅ <b>โพสต์แล้ว</b> · {e(job.page_name)}")
        tips = ""
        if when:
            tips = "\n\n🗑 ยกเลิกได้ถึงราว 30 นาทีก่อนเวลาโพสต์ (ระบบเช็กทุก ~30 นาที)"
            if jpeg:
                tips += "\n↩️ อยากเปลี่ยนภาพ: ตอบกลับข้อความนี้ด้วยภาพใหม่"
                if job.template != "none" or job.fit == "crop":
                    tips += "\n🔍 ครอปไม่ตรงจุด: ตอบกลับด้วยข้อความ เช่น ซูม ขวา / ซูมบนซ้าย 3 เท่า / ไม่ซูม"
        limit = 1000 if jpeg else 3800
        body_len = 480
        while True:
            body = e(util.short(job.message, body_len))
            text = f"{head}\n{self.title(job)}\n\n{body}{tips}"
            if util.len16(text) + 60 <= limit or body_len <= 60:
                break
            body_len -= 60
        buttons = [[self.btn("🗑 ยกเลิกโพสต์นี้", "cancel", job.id)]] if when else None
        photo = config.RENDERED_DIR / f"{job.id}.jpg" if jpeg else None
        mid = self.say(text, buttons, job=job, kind="preview", photo=photo)
        if mid:
            st["preview_msg"] = mid

    def check_live(self, job, st: dict) -> None:
        at = dt.datetime.fromtimestamp(st["publish_ts"], config.TZ) if st.get("publish_ts") else job.publish_at
        if self.now < at + MIN:
            return
        if st.get("dry"):
            st.update(state="live", live_at=util.iso(at))
            return
        late = self.now - at

        def cannot_check(err):
            self.log(st, f"could not check if live: {err}")
            if late > MIN * config.PUBLISH_CHECK_ALERT_MIN and self.once(st, "readfail"):
                self.say(f"⚠️ เช็กไม่ได้ว่า {self.title(job)} ขึ้นเพจหรือยัง ({e(err)})\nระบบจะเช็กต่อ ดูเองที่เพจได้",
                         job=job)
            if late > dt.timedelta(hours=24):
                st["state"] = "failed"

        pid = self.resolve_post_id(st)
        info = None
        if pid:
            try:
                info = self.fb(self.fb_page(st, job)).post_info(pid)
            except FBError as err:
                if not err.gone:
                    cannot_check(err)
                    return
        if info is None:  # no post id, or "does not exist": the page's own lists decide
            try:
                found = self.locate(st)
            except FBError as err:
                cannot_check(err)
                return
            if found is None:
                # not in the lists; before calling it deleted, ask about every id we know
                try:
                    alive = [x for x in (pid, st.get("object_id")) if x and self.fb(self.fb_page(st, job)).exists(x)]
                except FBError as err:
                    cannot_check(err)
                    return
                if alive:
                    if late > MIN * 5:  # it is there and its time has passed: treat as live, comment on what we have
                        st.update(state="live", live_at=util.iso(self.now))
                        if not st.get("post_id"):
                            st["comment_on"] = alive[0]
                        self.log(st, f"live (found {alive[0]} directly)")
                    return
                st.update(state="cancelled", by_user=True, object_id="", post_id="", publish_ts=None)
                self.log(st, "the scheduled post was deleted on Facebook")
                self.say(f"🗑 โพสต์ตั้งเวลาของ {self.title(job)} ไม่อยู่บน Facebook แล้ว (ถูกลบที่เพจ) ระบบจะไม่โพสต์ซ้ำ",
                         [[self.btn("↩️ โพสต์ใหม่", "undo", job.id)]], job=job)
                return
            st["post_id"] = found["post_id"]
            info = {"published": found["scheduled_ts"] is None, "link": found.get("link", "")}
        if info["published"] or (info["published"] is None and late > MIN * 5):
            st.update(state="live", link=info["link"], live_at=util.iso(self.now))
            self.log(st, "live")
            return
        if late > MIN * config.PUBLISH_CHECK_ALERT_MIN and self.once(st, "notlive:" + str(st.get("publish_ts"))):
            self.say(f"⚠️ ถึงเวลาแล้วแต่ {self.title(job)} ยังไม่ขึ้นเพจ\n"
                     "เช็กได้ที่ Meta Business Suite → โพสต์ที่ตั้งเวลาไว้", job=job)
        if late > dt.timedelta(hours=24):
            st["state"] = "failed"
            self.log(st, "never went live")

    # ---------------- comments
    def pending_comments(self, job, st: dict) -> list:
        return [c for c in job.comments if st["comments"].get(c["key"], {}).get("state") not in ("done", "gave_up")]

    def story(self, job, st: dict) -> None:
        """Once, right after the post went live: the same image as a Page story. Never retried
        (a story that may have gone up is not posted twice)."""
        if not job.post or not job.story or st.get("story") or (job.mode == "none" and not st.get("image")):
            return
        live_at = util.parse_time(st["live_at"]) if st.get("live_at") else None
        if not live_at or self.now - live_at > dt.timedelta(hours=config.STORY_WITHIN_HOURS):
            return
        if st.get("dry") or config.DRY_RUN:
            st["story"] = {"dry": True, "at": util.iso(self.now)}
            self.log(st, "story skipped (dry run)")
            return
        jpeg = self.build(job, st, keep_state=True)
        if not jpeg:
            st["story_tries"] = st.get("story_tries", 0) + 1
            if st["story_tries"] >= 3:
                st["story"] = {"error": "image", "at": util.iso(self.now)}
            return
        try:
            sid = self.fb(self.fb_page(st, job)).create_photo_story(jpeg)
            st["story"] = {"id": sid, "at": util.iso(self.now)}
            self.log(st, f"story posted {sid}")
        except FBError as err:
            st["story"] = {"error": util.scrub(str(err))[:200], "at": util.iso(self.now)}
            self.log(st, f"story failed: {err}")
            if self.once(st, "story_fail"):
                self.say(f"⚠️ ลงสตอรี่ของ {self.title(job)} ไม่ได้: {e(err)}\nโพสต์ขึ้นแล้วตามปกติ ถ้าอยากได้สตอรี่ กดแชร์เองในแอป",
                         job=job)

    def after_live(self, job, st: dict) -> None:
        self.story(job, st)
        if not self.pending_comments(job, st):
            st["state"] = "done"
            return
        st["state"] = "live"  # also reopens a done job when a comment was added later
        if not st.get("link") and not st.get("dry") and st.get("post_id"):
            try:
                st["link"] = self.fb(self.fb_page(st, job)).post_info(st["post_id"]).get("link", "")
            except FBError:
                pass
        if self.comments(job, st):
            st["state"] = "done"

    @staticmethod
    def rich(text: str) -> str:
        """Escape the owner-facing text, but turn ```...``` parts into <pre> blocks: Telegram shows a copy button
        on them, so a prompt to paste elsewhere is one tap (owner's ask 23 Dec 2026)."""
        parts = text.split("```")
        out = []
        for i, part in enumerate(parts):
            if i % 2:
                out.append("<pre>" + e(part.strip("\n")) + "</pre>")
            else:
                out.append(e(part))
        return "".join(out)

    def ask_owner(self, job, st: dict) -> None:
        """Send the job's question once at ask.at, with one button per choice; the answer lands in the status."""
        if st.get("asked") or self.now < job.ask_at:
            return
        buttons = [[self.btn(c, "answer", job.id, choice=c)] for c in job.ask_choices]
        mid = self.say(f"❓ <b>{e(job.title)}</b>\n\n{self.rich(job.ask_text)}\n\nกดปุ่มด้านล่างเพื่อตอบ", buttons, job=job)
        if mid:
            st["asked"] = mid
            self.log(st, "question sent")

    def watch(self, job, st: dict) -> None:
        """At watch.at: if the expected job (id ending with watch.expect, dated on/after this job) never arrived,
        tell the owner once; either way the watch is then done."""
        if st["state"] == "done":
            return
        st["state"] = "comments"
        if self.now < job.watch_at:
            return
        since = job.id[:10]
        got = [j.id for j in self.jobs if j.id != job.id and j.id[:10] >= since
               and (j.id == job.watch_expect or j.id.endswith("-" + job.watch_expect))]
        if got:
            self.log(st, f"expected job arrived: {got[0]}")
        else:
            self.say(f"⏰ <b>{e(job.title)}</b>\n\n{self.rich(job.watch_text)}", job=job)
            self.log(st, "expected job missing, owner told")
        st["state"] = "done"

    def step_comment_job(self, job, st: dict) -> None:
        if job.flag == "cancel":
            if st["state"] != "cancelled":
                st["state"] = "cancelled"
                self.log(st, "cancelled in file")
            return
        if st["state"] == "cancelled":
            st["state"] = "new"
        if job.flag == "hold" or st["state"] in ("cancelled", "skipped"):
            return
        if job.watch_expect:
            self.watch(job, st)
            return
        if job.ask_text and not st.get("answer"):
            self.ask_owner(job, st)
            st["state"] = "comments"
            return
        self.clip_reminder(job, st)
        self.cover_request(job, st)
        self.clip_thumb(job, st)
        if not self.pending_comments(job, st):
            st["state"] = "done"
            return
        st["state"] = "comments"
        if self.comments(job, st):
            st["state"] = "done"

    def cover_request(self, job, st: dict) -> None:
        """Clip jobs with their own cover prompt (image.mode upload): ask the owner for the cover on Telegram,
        from a day before the clip, the same way as post images (reply to the message with the picture)."""
        if job.mode != "upload" or not job.clip_at or st.get("image") or st["state"] == "cancelled":
            return
        if self.now < job.clip_at - dt.timedelta(hours=config.COVER_ASK_HOURS):
            return
        if self.now > job.clip_at + dt.timedelta(hours=24):
            return
        req_hash = short_hash(job.prompt, job.tool, job.tool_note)
        if st.get("request_hash") == req_hash:
            return
        tool = TOOLS.get(job.tool.lower(), job.tool or "ChatGPT")
        head = [f"🖼️ <b>ขอภาพปก{e(job.clip_label)}</b> · {e(job.page_name)}", self.title(job),
                f"ลงคลิป {util.th_time(job.clip_at)} · ส่งภาพก่อนลงคลิปได้เลย (แนวตั้ง 9:16)",
                f"ทำใน <b>{e(tool)}</b>" + (f" · {e(job.tool_note)}" if job.tool_note else "")]
        tail = "👉 ทำเสร็จแล้ว กด <b>ตอบกลับ (Reply)</b> ข้อความนี้ แล้วแนบภาพ พอคลิปขึ้นเพจ บอทจะตั้งเป็นหน้าปกให้"
        text = "\n".join(head) + f"\n\n<b>Prompt</b> (แตะกล่องเพื่อคัดลอก)\n<pre>{e(job.prompt)}</pre>\n\n" + tail
        mid = self.say(text, job=job, kind="request")
        if mid:
            st.update(request_msg=mid, request_open=True, request_at=util.iso(self.now), request_hash=req_hash)
            self.tg.pin(mid)
            self.log(st, "asked for the clip cover")

    def clip_thumb(self, job, st: dict) -> None:
        """Once the owner's clip is on the page, give it a cover made from the story image (thumb_from) with a
        big label. If Facebook refuses (e.g. some reels), send the cover on Telegram to set by hand."""
        own = job.mode == "upload"
        if not (job.thumb_from or own) or (st.get("thumb") or {}).get("done") or self.now > (job.clip_at or self.now) + dt.timedelta(hours=48):
            return
        if own and not st.get("image"):
            return  # waiting for the owner's cover
        th = st.setdefault("thumb", {})
        if int(th.get("tries") or 0) >= config.MAX_FB_ATTEMPTS:
            return
        words = next((c["on"] for c in job.comments if c["on"]), [])
        src_job = self.by_id.get(job.thumb_from) if job.thumb_from else None
        if not words or not (src_job or own):
            return
        try:
            video = self.find_video(job, words)
        except FBError:
            return
        if not video:
            return
        sst = (self.st.get(src_job.id) or {}) if src_job else {}
        try:
            if own:
                jpeg = media.cover_9x16(self.tg.download(st["image"]["file_id"]))
                raise _Ready(jpeg)
            data = self.tg.download(sst["image"]["file_id"]) if sst.get("image") else media.download(src_job.url) if src_job.url else None
            if not data:
                return  # the story image is not in yet
            title = job.thumb_title or (src_job.title or "").replace("ทีเซอร์", "").strip()
            jpeg = media.render_card("thumb_wide" if job.thumb_label == "PODCAST" else "thumb", data, {"label": job.thumb_label, "lines": [title] if title else []})
        except _Ready as ready:
            jpeg = ready.jpeg
        except (MediaError, TGError, KeyError) as err:
            th["tries"] = int(th.get("tries") or 0) + 1
            self.log(st, f"cover problem: {err}")
            return
        path = config.RENDERED_DIR / f"{job.id}-cover.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        if config.DRY_RUN or config.EXAMPLES:
            th.update(done=True, dry=True, at=util.iso(self.now))
            return
        try:
            self.fb(job.page).set_thumbnail(video["id"], jpeg)
            th.update(done=True, video=video["id"], at=util.iso(self.now))
            self.log(st, f"cover set on {video['id']}")
            self.say(f"🖼️ ตั้งหน้าปก{e(job.clip_label)}ให้แล้ว · {e(config.PAGES.get(job.page, job.page))}", job=job)
        except FBError as err:
            th["tries"] = int(th.get("tries") or 0) + 1
            self.log(st, f"could not set the cover: {err}")
            if th["tries"] >= config.MAX_FB_ATTEMPTS or "permission" in str(err).lower() or "support" in str(err).lower():
                th.update(done=True, manual=True, at=util.iso(self.now))
                self.say(f"🖼️ Facebook ไม่ให้บอทเปลี่ยนหน้าปก{e(job.clip_label)}เอง นี่คือภาพหน้าปกที่ทำไว้ "
                         f"แก้คลิปแล้วเลือกภาพนี้เป็นปกได้เลยครับ", job=job, photo=path)

    def clip_reminder(self, job, st: dict) -> None:
        """For a clip the owner posts by hand: from the morning (BRIEF_AT) of the clip day send the caption to copy, nudge 30 min before; if the clip
        is still not on the page an hour after clip_at, remind once more. Nothing once the clip is seen."""
        if not job.clip_at or st.get("clip_seen"):
            return
        words = next((c["on"] for c in job.comments if c["on"]), [])
        now = self.now
        early_at = job.clip_at.replace(hour=config.BRIEF_AT[0], minute=config.BRIEF_AT[1], second=0, microsecond=0)
        early_at = min(early_at, job.clip_at - MIN * 30)
        if not words or now < early_at or now > job.clip_at + dt.timedelta(hours=6):
            return
        try:
            seen = self.find_video(job, words)
        except FBError:
            seen = None
        if seen:
            st["clip_seen"] = True
            self.log(st, "clip is on the page")
            return
        late = now >= job.clip_at + MIN * 60
        page = config.PAGES.get(job.page, job.page)
        if not late and now < job.clip_at - MIN * 30:
            if not self.once(st, "clip_early"):
                return  # the caption went out this morning; nudge again 30 min before
        elif not late and "clip_early" in st["notified"]:
            if self.once(st, "clip_soon"):
                cap = (f"\n\nแคปชัน (แตะที่กล่องเพื่อคัดลอก):\n<pre>{e(job.caption.strip())}</pre>"
                       if job.caption.strip() else "")
                self.say(f"⏰ อีก 30 นาทีลง{e(job.clip_label)} · {e(page)} · {job.clip_at:%H:%M}\n"
                         f"<b>{e(job.title)}</b>{cap}\n\nภาพปกส่งไว้แล้วเมื่อเช้า (เลื่อนขึ้นไปดู)"
                         + ("\nแคปชันต้องมีคำว่า " + " + ".join(f"“{e(w)}”" for w in words) if words else ""),
                         job=job)
                self.log(st, "clip nudge sent")
            return
        elif not self.once(st, "clip_late" if late else "clip_soon"):
            return
        head = (f"⏰ ยังไม่เห็น{e(job.clip_label)}บนเพจ · {e(page)} · ควรลง {job.clip_at:%H:%M}" if late
                else f"⏰ ถึงเวลาลง{e(job.clip_label)} · {e(page)} · {job.clip_at:%H:%M}" if now >= job.clip_at - MIN * 30
                else f"📋 แคปชัน{e(job.clip_label)}วันนี้ · {e(page)} · ลง {job.clip_at:%H:%M} (ลงก่อนหรือหลังเวลานิดหน่อยได้ ลงแล้วกดแชร์คลิปลงสตอรี่เพจด้วย)")
        text = f"{head}\n<b>{e(job.title)}</b>"
        if job.caption.strip():
            text += f"\n\nแคปชัน (แตะที่กล่องเพื่อคัดลอก):\n<pre>{e(job.caption.strip())}</pre>"
        text += ("\n\nแคปชันต้องมีคำว่า " + " + ".join(f"“{e(w)}”" for w in words)
                 + " ระบบถึงจะเจอคลิปและลงคอมเมนต์ให้")
        if late:
            text += "\nถ้าลงไปแล้ว ไม่ต้องทำอะไร ระบบจะคอมเมนต์ให้เองเมื่อเจอคลิป"
        self.say(text, job=job)
        if not late and job.thumb_from:
            path = self.thumb_file(job)
            if path:
                self.say(f"🖼️ หน้าปก{e(job.clip_label)} ตอนลงคลิปเลือกภาพนี้เป็นปกได้เลย "
                         "(ถ้าลืม บอทจะพยายามตั้งปกให้หลังคลิปขึ้นเพจ)", job=job, photo=path)
        self.log(st, "clip reminder sent" + (" (late)" if late else ""))

    def thumb_file(self, job):
        """The 9:16 cover from the story's teaser image with the clip's big label; None if not ready."""
        src_job = self.by_id.get(job.thumb_from)
        if not src_job:
            return None
        sst = self.st.get(src_job.id) or {}
        try:
            data = self.tg.download(sst["image"]["file_id"]) if sst.get("image") else media.download(src_job.url) if src_job.url else None
            if not data:
                return None
            title = job.thumb_title or (src_job.title or "").replace("ทีเซอร์", "").strip()
            jpeg = media.render_card("thumb_wide" if job.thumb_label == "PODCAST" else "thumb", data, {"label": job.thumb_label, "lines": [title] if title else []})
        except (MediaError, TGError, KeyError) as err:
            print(f"cover for {job.id} not made: {type(err).__name__}")
            return None
        path = config.RENDERED_DIR / f"{job.id}-cover.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        return path

    def comments(self, job, st: dict) -> bool:
        """Try every pending comment. True when all of them are finished."""
        for c in self.pending_comments(job, st):
            cs = st["comments"].setdefault(c["key"], {"state": "pending"})
            self.try_comment(job, st, c, cs)
        return not self.pending_comments(job, st)

    def video_since(self, job) -> str:
        if job.date_key:
            day = dt.datetime.strptime(job.date_key, "%Y-%m-%d").replace(tzinfo=config.TZ)
            return fb_time(day - dt.timedelta(days=2))
        return fb_time(self.now - dt.timedelta(days=7))

    def find_video(self, job, words: list[str], recent=True):
        """recent=True: only clips posted around this job's date (the clip the owner just posted).
        recent=False: any clip on the page (a link to an older story)."""
        if config.EXAMPLES:  # pretend the clip is already on the page
            return {"id": "example-video", "link": "https://www.facebook.com/reel/EXAMPLE"}
        if not self.fb(job.page).ready:
            return None
        return self.fb(job.page).find_video(words, self.video_since(job) if recent else "")

    def job_link(self, job_id: str):
        other = self.by_id.get(job_id)
        if not other:
            return None
        ost = self.st[other.id]
        if ost["state"] not in ("live", "done"):
            return None
        if ost.get("dry"):
            return f"https://www.facebook.com/{ost.get('post_id')}"
        if not ost.get("link") and ost.get("post_id"):
            try:
                ost["link"] = self.fb(self.fb_page(ost, other)).post_info(ost["post_id"]).get("link", "")
            except FBError:
                return None
        return ost.get("link") or None

    def resolve(self, job, st: dict, refs: list[str], recent=True):
        """(link, missing-text). refs = ['job:<id>'] or words a clip caption must contain."""
        jobs = [r[4:] for r in refs if r.startswith("job:")]
        words = [r for r in refs if not r.startswith("job:")]
        if jobs:
            if jobs[0] not in self.by_id and self.once(st, "noref:" + jobs[0]):
                self.say(f"⚠️ คอมเมนต์ของ {self.title(job)} อ้างถึงงาน {e(jobs[0])} ที่ไม่มีในคิว", job=job)
            link = self.job_link(jobs[0])
            return (link, None) if link else (None, f"โพสต์ {jobs[0]} ขึ้นเพจ")
        v = self.find_video(job, words, recent)
        return (v["link"], None) if v else (None, "คลิปที่มีคำว่า " + " + ".join(words))

    def comment_wait(self, job, st: dict, cs: dict, need: list[str]) -> None:
        cs["waiting"] = need
        # count from when the clip/post is due, not from when the job was queued (stories are queued days ahead)
        start = max([util.parse_time(cs["since"])] + [t for t in (job.clip_at, job.publish_at) if t])
        if self.now - start > dt.timedelta(hours=config.COMMENT_GIVE_UP_HOURS):
            cs["state"] = "gave_up"
            self.log(st, "comment gave up: " + "; ".join(need))
            self.say(f"💬 เลิกรอคอมเมนต์ของ {self.title(job)} แล้ว (รอครบ {config.COMMENT_GIVE_UP_HOURS} ชม.)\n"
                     f"ยังไม่เจอ: {e('; '.join(need))}", job=job)

    LINKISH = ("http", "www.", ".com", ".net", ".ly", "line.me", "@line", "t.me/")

    def like_comments(self, job, st: dict) -> None:
        """Like (👍) viewers' comments on our live posts and the owner's clips for the first couple of days, so
        commenters feel seen. Skips our own comments and anything with a link (spam)."""
        if config.DRY_RUN or config.EXAMPLES or st.get("dry") or st.get("likes_off"):
            return
        objs = []
        if job.post and st.get("post_id") and st["state"] in ("live", "done") and job.publish_at:
            if self.now - job.publish_at <= dt.timedelta(hours=config.LIKE_COMMENTS_HOURS):
                objs.append(st["post_id"])
        if not job.post and job.clip_at and self.now - job.clip_at <= dt.timedelta(hours=config.LIKE_COMMENTS_HOURS):
            objs += sorted({cs.get("target") for cs in st["comments"].values() if cs.get("target")})
        if not objs:
            return
        fb = self.fb(self.fb_page(st, job) if job.post else job.page)
        liked = st.setdefault("liked", [])
        for obj in objs:
            try:
                comments = fb.list_comments(obj)
            except FBError:
                continue
            done = 0
            for c in comments:
                cid = str(c.get("id", ""))
                msg = (c.get("message") or "").lower()
                if (not cid or cid in liked or str((c.get("from") or {}).get("id", "")) == fb.page_id
                        or any(x in msg for x in self.LINKISH)):
                    continue
                try:
                    fb.like_comment(cid)
                except FBError as err:
                    if err.auth or "permission" in str(err).lower():
                        st["likes_off"] = True
                        self.alert_once("likes:" + job.page, f"👍 บอทกดถูกใจคอมเมนต์ใน {e(job.page_name)} ไม่ได้ "
                                        f"(token ไม่มีสิทธิ์) ตอนนี้ปิดไว้ก่อน\n{e(err)}", hours=48)
                        return
                    continue
                liked.append(cid)
                done += 1
                if done >= config.LIKE_PER_RUN:
                    break
        st["liked"] = liked[-500:]

    def pin_hint(self, job, st: dict, text: str, target: str) -> None:
        """Facebook has no API to pin a comment, so tell the owner, with a button straight to the post."""
        official = any(d in text for d in ("dvidshub.net", "navair.navy.mil", "war.gov", "aaro.mil"))
        if ("facebook.com" not in text and not official) or not self.once(st, "pin:" + target):
            return
        url = st.get("link") if job.post else ""
        url = url or f"https://www.facebook.com/{target}"
        self.say(f"📌 ปักหมุดคอมเมนต์ที่มีลิงก์ใต้ {self.title(job)} ได้เลยครับ "
                 f"(กดเปิดโพสต์ → แตะค้างที่คอมเมนต์ของเพจ → ปักหมุด)", buttons=[[("เปิดโพสต์", "url:" + url)]], job=job)

    def upgrade_fallbacks(self, job, st: dict) -> None:
        """A comment that went up with its fallback text (the clip was posted late) is edited into the
        real comment with the clip link once the clip shows up, for up to COMMENT_GIVE_UP_HOURS."""
        for c in job.comments:
            cs = st["comments"].get(c["key"]) or {}
            if not (cs.get("fallback") and cs.get("state") == "done" and cs.get("id")
                    and (c["link_to"] or c["link_to_2"])):
                continue
            if self.now - util.parse_time(cs["at"]) > dt.timedelta(hours=config.COMMENT_GIVE_UP_HOURS):
                cs["fallback"] = False
                continue
            link, link2, missing = c["link"], "", None
            if c["link_to"]:
                link, missing = self.resolve(job, st, c["link_to"], recent=False)
            if c["link_to_2"] and not missing:
                link2, missing = self.resolve(job, st, c["link_to_2"], recent=False)
            if missing:
                continue
            text = c["text"].replace("{link2}", link2 or "")
            if link:
                text = text.replace("{link}", link) if "{link}" in text else (text.rstrip() + "\n" + link).strip()
            if not (config.DRY_RUN or st.get("dry") or str(cs["id"]).startswith("dry-")):
                try:
                    self.fb(self.fb_page(st, job)).edit_comment(cs["id"], text)
                except FBError as err:
                    cs["upgrade_tries"] = int(cs.get("upgrade_tries") or 0) + 1
                    self.log(st, f"could not edit the fallback comment: {err}")
                    if cs["upgrade_tries"] >= config.MAX_FB_ATTEMPTS:
                        cs["fallback"] = False
                    continue
            cs["fallback"] = False
            cs["upgraded_at"] = util.iso(self.now)
            self.log(st, "fallback comment edited to add the clip link")
            self.say(f"🔗 ใส่ลิงก์คลิปในคอมเมนต์ใต้ {self.title(job)} แล้ว\n{e(link)}", job=job)
            self.pin_hint(job, st, text, cs.get("target") or "")

    def try_comment(self, job, st: dict, c: dict, cs: dict) -> None:
        if c["after"] and self.now < c["after"]:
            return
        cs.setdefault("since", util.iso(self.now))
        need = []
        target_link = ""
        if c["on"]:
            v = self.find_video(job, c["on"])
            if v:
                target, target_link = v["id"], v["link"]
            else:
                target = None
                need.append("คลิปที่มีคำว่า " + " + ".join(c["on"]))
        else:
            target = self.resolve_post_id(st) or st.get("comment_on") or st.get("object_id")
            if not target:
                need.append("id ของโพสต์นี้")
        target_missing = bool(need)
        link = c["link"]
        if c["link_to"]:
            found, missing = self.resolve(job, st, c["link_to"], recent=False)
            link = found or link
            if missing:
                need.append(missing)
        link2 = ""
        if c["link_to_2"]:
            link2, missing = self.resolve(job, st, c["link_to_2"], recent=False)
            if missing:
                need.append(missing)
        if c["wait_for"]:
            _, missing = self.resolve(job, st, c["wait_for"])
            if missing:
                need.append(missing)
        text = c["text"]
        waited = self.now - util.parse_time(cs["since"])
        if need and not target_missing and c["fallback_text"] and waited >= MIN * config.COMMENT_FALLBACK_MIN:
            self.log(st, "link not found in time, posting the fallback comment: " + "; ".join(need))
            need, text, link = [], c["fallback_text"], c["link"]
            cs["fallback"] = True
        if need:
            self.comment_wait(job, st, cs, need)
            return
        if link2 and text == c["text"]:
            text = text.replace("{link2}", link2)
        if link:
            text = text.replace("{link}", link) if "{link}" in text else (text.rstrip() + "\n" + link).strip()
        if config.DRY_RUN or st.get("dry") or str(target).startswith("dry-"):
            cid = "dry-comment"
        else:
            fb = self.fb(job.page if c["on"] else self.fb_page(st, job))
            cid = None
            try:
                cid = fb.find_comment(target, text)  # already there (lost status, unclear error)?
            except FBError as err:
                if cs.get("unsure"):
                    self.log(st, f"cannot check comments after an unclear error, waiting: {err}")
                    self.comment_wait(job, st, cs, ["เช็กคอมเมนต์เดิมใต้โพสต์ (Facebook ไม่ตอบ)"])
                    return
            if not cid:
                try:
                    cid = fb.comment(target, text, c.get("photo", ""))
                except FBError as err:
                    cs["attempts"] = int(cs.get("attempts") or 0) + 1
                    if err.ambiguous:
                        cs["unsure"] = True
                    self.log(st, f"comment error: {err}")
                    if err.auth:
                        self.alert_once("token:" + job.page,
                                        f"🔑 token ของ {e(job.page_name)} ใช้ไม่ได้แล้ว ทำขั้น 3.4–3.6 ในคู่มือใหม่", hours=12)
                    if cs["attempts"] >= config.MAX_FB_ATTEMPTS:
                        cs["state"] = "gave_up"
                        self.say(f"❌ คอมเมนต์ใต้ {self.title(job)} ไม่สำเร็จ\n{e(err)}", job=job)
                    return
        cs.update(state="done", id=cid, at=util.iso(self.now), target=str(target))
        cs.pop("waiting", None)
        cs.pop("unsure", None)
        self.log(st, f"commented on {target}")
        self.pin_hint(job, st, text, str(target))
        if c["on"] or config.DRY_RUN:  # clips posted by hand get a message; the rest shows in the summary
            where = f"\nใต้คลิป: {e(target_link)}" if target_link else ""
            self.say(f"💬 คอมเมนต์แล้ว · {e(job.page_name)} · {self.title(job)}{where}\n\n{e(util.short(text, 300))}",
                     job=job)

    # ------------------------------------------------------------------ overviews
    def line(self, job) -> str:
        st = self.st[job.id]
        state = st["state"]
        when = f"{job.publish_at:%H:%M}" if job.post and job.publish_at else "--:--"
        link = f" · <a href=\"{e(st['link'])}\">ดู</a>" if st.get("link") else ""
        pending = self.pending_comments(job, st)
        extra = f" · 💬 รอ {len(pending)}" if pending and state in ("live", "comments") else ""
        label = STATE_TH.get(state, state)
        if not job.post and state == "done":
            label = "คอมเมนต์แล้ว"
        return f"{ICON.get(state, '•')} {when} {e(util.short(job.title, 45))} — {label}{extra}{link}"

    def day_rows(self, day) -> list[str]:
        rows = [j for j in self.jobs if (j.publish_at or self.now).date() == day]
        out = []
        for page, name in config.PAGES.items():
            mine = sorted([j for j in rows if j.page == page], key=lambda j: j.publish_at or self.now)
            if mine:
                out.append(f"<i>{e(name)}</i>")
                out.extend(self.line(j) for j in mine)
        return out

    def overview(self) -> str:
        today = self.now.date()
        out = [f"📋 <b>งานในคิว</b> ({util.th_time(self.now)})"]
        for day, label in ((today, "วันนี้"), (today + dt.timedelta(days=1), "พรุ่งนี้")):
            rows = self.day_rows(day)
            if rows:
                out.append(f"\n<b>{label}</b>")
                out.extend(rows)
        if len(out) == 1:
            out.append("ยังไม่มีงาน")
        return "\n".join(out)

    @staticmethod
    def story_name(j) -> str:
        """Short story name for the brief, from the job title (e.g. "คลิปฉบับเต็ม บ้านผีญี่ปุ่น (ลงคลิปเอง)" → "บ้านผีญี่ปุ่น")."""
        t = re.sub(r"\s*\([^)]*\)\s*$", "", j.title or "").strip()
        m = re.match(r"(?:คอมเมนต์ใต้คลิป\s*(?:EP\.\d|PODCAST)|คลิปฉบับเต็ม)\s+(.+)", t)
        if m:
            return m.group(1).strip()
        if ":" in t:
            return t.split(":", 1)[1].strip()
        return t

    def clip_rows(self, day) -> list[str]:
        jobs = sorted((j for j in self.jobs if not j.post and j.clip_at and j.clip_at.date() == day
                       and self.st[j.id]["state"] not in ("cancelled", "skipped", "moved")), key=lambda j: j.clip_at)
        rows = []
        for j in jobs:
            story = util.short(self.story_name(j), 32)
            kind = j.clip_label.replace("คลิป", "").strip() or j.clip_label
            todo = ("ทำใน NotebookLM" if "PODCAST" in kind else "ต่อ EP.1 กับ EP.2 ใน CapCut" if "ฉบับเต็ม" in kind
                    else "ตัดจากคลิปทางการ (DVIDS) ตามข้อความขอคลิปในแชทนี้" if "UAP" in kind
                    else "ต่อคลิปฉบับเต็มหลายเรื่องใน CapCut" if "รวม" in kind
                    else "เจนวิดีโอจากไฟล์ xlsx แล้วตัดใน CapCut")
            if "UAP" in kind:
                kind = "คลิป UAP"
            done = " ✅ ลงแล้ว" if self.st[j.id].get("clip_seen") else ""
            rows.append(f"🕒 <b>{j.clip_at:%H:%M}</b> · {e(config.PAGES.get(j.page, j.page))}{done}\n"
                        f"     {e(kind)} {e(story)} → {e(todo)}")
        return rows

    def queue_check(self) -> None:
        """Owner, 26 Dec 2026: if Claude runs out of usage the 08:25 queue run does not happen. At 10:00, a page with no
        post at all queued for today gets one alert, with the line to type in the main chat once usage is back."""
        if config.EXAMPLES or config.DRY_RUN:
            return
        today = self.now.strftime("%Y-%m-%d")
        if (self.now.hour, self.now.minute) < config.QUEUE_CHECK_AT or self.rt.data.get("queuecheck_date") == today:
            return
        self.rt.data["queuecheck_date"] = today
        d = self.now.date()
        missing = [config.PAGES[p] for p in config.PAGES
                   if not any(j.page == p and j.post and j.publish_at and j.publish_at.date() == d for j in self.jobs)]
        if not missing:
            return
        self.say("⚠️ <b>ยังไม่มีโพสต์ของวันนี้ในคิว</b>: " + ", ".join(util.esc(m) for m in missing) + "\n"
                 "รอบเข้าคิว 08:25 อาจไม่ได้ทำงาน (เช่น เครดิต Claude หมด) โพสต์ที่เข้าคิวไว้แล้วยังลงตามปกติ\n"
                 "พอเครดิตกลับมา พิมพ์ในแชทหลักของ Claude ว่า\n<pre>ทำงานต่อ</pre>")

    def morning_brief(self) -> None:
        """Every morning: which clips the owner posts today, which to make for tomorrow, which images are due."""
        if config.EXAMPLES or config.DRY_RUN:
            return
        today = self.now.strftime("%Y-%m-%d")
        if (self.now.hour, self.now.minute) < config.BRIEF_AT or self.rt.data.get("brief_date") == today:
            return
        d = self.now.date()
        now_rows, next_rows = self.clip_rows(d), self.clip_rows(d + dt.timedelta(days=1))
        imgs = sorted((j for j in self.jobs if j.post and j.mode == "upload" and j.publish_at and j.publish_at.date() == d
                       and not self.st[j.id].get("image") and self.st[j.id]["state"] in ("new", "wait_image", "ask_late")),
                      key=lambda j: j.publish_at)
        out = [f"☀️ <b>งานของคุณวันนี้</b> · {util.th_date(self.now)}"]
        out.append("\n🎬 <b>ลงคลิปวันนี้</b>")
        out.extend(now_rows or ["• ไม่มีคลิปต้องลงวันนี้"])
        out.append("\n🛠️ <b>ทำคลิปไว้สำหรับพรุ่งนี้</b>")
        out.extend(next_rows or ["• ไม่มี"])
        if imgs:
            out.append(f"\n🎨 <b>ภาพที่ต้องส่งวันนี้</b> {len(imgs)} ภาพ (ข้อความขอภาพปักหมุดไว้ด้านบน)")
            out.extend(f"• {j.publish_at:%H:%M} · {e(config.PAGES.get(j.page, j.page))} — {e(util.short(j.title, 45))}" for j in imgs)
        bot = sorted((j for j in self.jobs if j.post and j.publish_at and j.publish_at.date() == d
                      and self.st[j.id]["state"] not in ("cancelled", "skipped", "moved")), key=lambda j: j.publish_at)
        if bot:
            out.append(f"\n🤖 <b>บอทโพสต์ให้เองวันนี้</b> {len(bot)} โพสต์")
            out.extend(f"• {j.publish_at:%H:%M} · {e(config.PAGES.get(j.page, j.page))} — {e(util.short(j.title, 40))}" for j in bot)
        out.append("\nปกคลิปบอททำให้ · แคปชันกับภาพปกของคลิปวันนี้ส่งตามมาใต้ข้อความนี้ · ข้อความนี้ปักหมุดไว้ทั้งวัน")
        mid = self.say("\n".join(out))
        if mid:
            self.rt.data["brief_date"] = today
            old = self.rt.data.get("brief_msg")
            if old:  # one pinned to-do list at a time (owner's ask 24 Dec 2026)
                self.tg.unpin(old)
            self.tg.pin(mid)
            self.rt.data["brief_msg"] = mid

    def podcast_srt_ask(self) -> None:
        """The day before a PODCAST clip: ask for its .srt, with a ready-to-copy order for a new Claude chat."""
        if config.EXAMPLES or config.DRY_RUN:
            return
        pins = self.rt.data.setdefault("srt_pins", {})
        for jid, p in list(pins.items()):  # the PODCAST went out (or left the queue): unpin the ask
            job = self.by_id.get(jid)
            if job is None or not job.clip_at or self.now > job.clip_at:
                self.close_srt_ask(jid, "⌛ ปิดข้อความเตรียม PODCAST แล้ว")
        if (self.now.hour, self.now.minute) < config.BRIEF_AT:
            return
        done = self.rt.data.setdefault("srt_ask", [])
        tomorrow = self.now.date() + dt.timedelta(days=1)
        for j in self.jobs:
            if (j.post or not j.clip_at or j.clip_at.date() != tomorrow or "PODCAST" not in (j.clip_label or "")
                    or j.id in done or self.st[j.id]["state"] in ("cancelled", "skipped", "moved")):
                continue
            first = (j.caption.strip().split("\n")[0] if j.caption.strip() else j.title).replace("🎧 PODCAST | ", "")
            story = first.split("|")[0].strip()
            page = config.PAGES.get(j.page, j.page)
            style = {
                "lore": "epic big-budget historical war film still",
                "sleeper": "epic big-budget mystery thriller film still",
                "ghost": "big-budget atmospheric horror film still, cold desaturated green tone",
            }.get(j.page, "epic big-budget film still")
            order = ("จาก .srt ที่คุณเพิ่งทำ ช่วยทำ \"ตารางภาพ PODCAST\" สำหรับเจนภาพนิ่ง 16:9 ตามกฎนี้ทุกข้อ\n"
                     f"(เพจ {page} เรื่อง {story})\n\n"
                     "รูปแบบตาราง: 5 คอลัมน์ ชื่อหัวตารางตามนี้เป๊ะ: Shot No. | Visual | Voiceover | Prompt 1 | Prompt 2\n"
                     "- Shot No. = เลขแถว 1, 2, 3 … (ประมาณ 1 แถวต่อ 20 วินาที)\n"
                     "- แถวละ 2 ภาพ (ภาพละประมาณ 10 วินาที) ถ้าช่วงสั้นใช้ภาพเดียวและเว้น Prompt 2 ว่าง\n"
                     "- Visual ต้องขึ้นต้นด้วยเวลาจาก .srt รูปแบบ hh:mm:ss,mmm ตรงกับ .srt เป๊ะ:\n"
                     "  2 ภาพ: \"⏱ 00:00:00,000 → 00:00:10,200 → 00:00:21,400 · 2 ภาพ\"\n"
                     "  1 ภาพ: \"⏱ 00:00:21,400 → 00:00:30,000 · ภาพเดียว\"\n"
                     "  แล้วต่อด้วยคำอธิบายภาพภาษาไทยสั้นๆ\n"
                     "- เวลาแถวต่อไปต้องเริ่มตรงกับเวลาจบของแถวก่อน และแถวแรกเริ่มที่ 00:00:00,000 แถวสุดท้ายจบที่เวลาจบของ .srt\n"
                     "- Voiceover = ข้อความใน .srt ช่วงเวลานั้น\n\n"
                     "กฎภาพ:\n"
                     "- ภาพแรก (Shot 1 ภาพ 1) ต้องแสดงสิ่งที่ประโยคเปิดพูดถึงตรงๆ และเป็นภาพที่แรงและยิ่งใหญ่ที่สุดของคลิป ให้คนหยุดเลื่อนฟีด ห้ามเป็นภาพวิวทั่วไป\n"
                     "- ทุกภาพต้องแสดงสิ่งที่กำลังคุยกันในช่วงเวลานั้นให้ชัดที่สุด\n"
                     "- Prompt เป็นภาษาอังกฤษ ภาพนิ่ง ไม่ใช่วิดีโอ\n"
                     "- ทุก prompt ขึ้นต้นด้วยประโยคบอกยุค สถานที่ และสภาพอากาศ (ห้ามใส่วงเล็บ [ ])\n"
                     "- ห้ามใช้ชื่อคนจริง ใช้บทบาทแทน เช่น \"an emperor\", \"a soldier\"\n"
                     "- ทุกภาพที่มีตัวละคร ต้องเขียนลักษณะ 4 อย่างครบทุกครั้ง: เพศและเชื้อชาติ, อายุและรูปร่าง, ผมและใบหน้า, เครื่องแต่งกายละเอียด ตัวละครเดิมต้องเขียนเหมือนเดิมทุกภาพ เสื้อผ้าตรงยุค\n"
                     f"- สไตล์: {style}, 8K photorealistic, dramatic cinematic lighting, strong contrast, rim light, volumetric haze, anamorphic lens, rich film color grade, sense of grand scale\n"
                     "- ทุก prompt ลงท้ายด้วยข้อความนี้เป๊ะ: clean image without overlays, no captions, no timestamps, no on-screen text, no watermarks, no letterboxing, no borders, fill the frame, aspect_ratio: 16:9\n\n"
                     "ตอบเป็นตารางเดียวครบทุกแถวจนจบคลิป ไม่ต้องอธิบายอื่น")
            text = (f"🎧 <b>เตรียม PODCAST พรุ่งนี้</b> · {e(page)}\n"
                    f"เรื่อง {e(story)} (ลงพรุ่งนี้ {j.clip_at:%H:%M})\n\n"
                    "1. ทำเสียงใน NotebookLM แล้วให้ Gemini ทำไฟล์ .srt\n"
                    "2. ในแชต Gemini เดิม วางข้อความด้านล่าง ได้ตารางแล้วกด Export to Sheets → File → Download → .xlsx แล้วกดปุ่ม ✅ ใต้ข้อความนี้\n"
                    "3. เจนภาพจากตาราง ใส่แอปเรียงภาพตาม SRT โหมด Podcast (ลาก .srt + ตาราง .xlsx + ไฟล์เสียง + ภาพ)\n\n"
                    f"<pre>{e(order)}</pre>")
            mid = self.say(text, buttons=[[self.btn("✅ ได้ตารางภาพแล้ว", "srt_done", j.id)]])
            if mid:
                done.append(j.id)
                pins[j.id] = {"msg": mid, "head": f"{page} · {story}"}
                self.tg.pin(mid)
        del done[:-50]

    def close_srt_ask(self, job_id: str, note: str) -> None:
        p = self.rt.data.setdefault("srt_pins", {}).pop(job_id, None)
        if not p:
            return
        self.tg.edit(p["msg"], f"{note} · {e(p['head'])}")
        self.tg.unpin(p["msg"])

    def daily_summary(self) -> None:
        if config.EXAMPLES:
            return
        today = self.now.strftime("%Y-%m-%d")
        if self.now.hour < config.SUMMARY_HOUR or self.rt.data.get("summary_date") == today:
            return
        rows = self.day_rows(self.now.date())
        tomorrow = [j for j in self.jobs if j.publish_at and j.publish_at.date() == self.now.date() + dt.timedelta(days=1)]
        missing = self.missing_stories()
        if not rows and not tomorrow and not missing:
            self.rt.data["summary_date"] = today
            return
        out = [f"🌙 <b>สรุปวันที่ {util.th_date(self.now)}</b>"] + rows
        if tomorrow:
            sched = sum(1 for j in tomorrow if self.st[j.id]["state"] == "scheduled")
            wait = sum(1 for j in tomorrow if self.st[j.id]["state"] == "wait_image")
            out.append(f"\n<b>พรุ่งนี้</b> {len(tomorrow)} งาน · ตั้งเวลาแล้ว {sched}" + (f" · 🎨 รอภาพ {wait}" if wait else ""))
        if missing:
            out.append("")
            out.extend(missing)
        if self.say("\n".join(out)):
            self.rt.data["summary_date"] = today

    def weekly_report(self) -> None:
        """Sunday night (or on request): views, reactions, comments, shares of last week's posts and clips."""
        if config.EXAMPLES:
            return
        week = self.now.strftime("%G-W%V")
        due = (self.now.weekday() == config.REPORT_WEEKDAY and self.now.hour >= config.REPORT_HOUR
               and self.rt.data.get("report_week") != week)
        if not due and not self.want_report:
            return
        until = self.now
        since = until - dt.timedelta(days=7)
        saved = {"made": util.iso(self.now), "since": util.iso(since), "pages": {}}
        tags = report.tags_from_status(config.STATUS_DIR)
        reply_to = self.want_report if self.want_report is not True else None
        for page, name in config.PAGES.items():
            fb = self.fb(page)
            if not fb.ready:
                continue
            try:
                items = report.Collector(fb).collect(since)
            except FBError as err:
                self.say(f"⚠️ ดึงยอดของ {e(name)} ไม่ได้: {e(err)}", reply_to=reply_to)
                continue
            report.label(items, tags)
            saved["pages"][page] = items
            self.say(report.page_text(name, items, since, until, e), reply_to=reply_to)
        out = config.STATE_DIR / "reports" / f"{self.now:%Y-%m-%d}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(saved, ensure_ascii=False, indent=1))
        if due:
            self.rt.data["report_week"] = week

    def missing_stories(self) -> list[str]:
        """Teaser days in the next few days that have no story teaser queued yet."""
        have = {(j.page, j.publish_at.date()) for j in self.jobs
                if j.publish_at and j.id.endswith("-teaser")}
        out = []
        for page, (start, every) in config.STORY_CYCLES.items():
            first = dt.date.fromisoformat(start)
            for ahead in range(1, config.STORY_WARN_DAYS + 1):
                day = self.now.date() + dt.timedelta(days=ahead)
                if (day - first).days % every == 0 and (page, day) not in have:
                    when = "พรุ่งนี้" if ahead == 1 else "อีก 2 วัน"
                    out.append(f"⚠️ <b>{config.PAGES[page]}</b> ยังไม่มีเรื่องใหม่สำหรับทีเซอร์{when} "
                               f"({util.th_date(dt.datetime.combine(day, dt.time(18), config.TZ))} 18:00) "
                               f"สั่งทำเรื่องใหม่ในแชท Claude ได้เลย")
        return out


HELP = """🤖 <b>Beat Autopost</b>
• ข้อความ 🎨 ขอภาพ → ทำภาพ แล้วกด <b>ตอบกลับ (Reply)</b> ข้อความนั้นพร้อมแนบภาพ
• ภาพจริงที่ของอยู่เล็กในภาพ → ใส่คำบรรยายภาพตอนส่ง เช่น <b>ซูม ล่างขวา</b> หรือ <b>ซูมกลาง 3 เท่า</b> (บน ล่าง ซ้าย ขวา กลาง บนซ้าย บนขวา ล่างซ้าย ล่างขวา) บอทจะครอปเข้าไปให้
• ภาพตัวอย่าง 📅 → กด 🗑 เพื่อยกเลิก หรือตอบกลับด้วยภาพใหม่เพื่อเปลี่ยนภาพ
• ข้อความขอภาพที่ยังไม่ได้ส่งจะถูกปักหมุดไว้ด้านบน ส่งภาพแล้วจะย่อเหลือบรรทัดเดียว ✅
• พิมพ์ ค้างภาพ (หรือ /pending) ดูโพสต์ที่ยังรอภาพ
• พิมพ์ รายงาน (หรือ /report) ดูยอด 7 วันล่าสุดของทุกเพจ (ส่งให้เองทุกคืนวันอาทิตย์)
• พิมพ์ /status ดูงานวันนี้และพรุ่งนี้
ระบบเช็กทุก ~30 นาที ข้อความที่ส่งมาจะได้คำตอบในรอบถัดไป"""
