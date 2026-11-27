"""One run: read Telegram, move every job one step forward, send alerts, save state.

Job states (status file "state"):
  new -> wait_image (upload jobs, until the photo arrives) -> scheduled (on Facebook, waiting for its time)
  -> live (on the page) -> done (comments finished too)
  ready     = has everything but could not go to Facebook yet (error, too far ahead, retry next run)
  ask_late  = too late to post on time, asked on Telegram whether to post now
  comments  = comment-only job (post: false), waiting for the clip
  final: cancelled, skipped, missed, failed
"""
import datetime as dt
import hashlib
import shutil
import traceback

from . import config, media, util
from .fb import FB, FBError
from .media import MediaError
from .store import FINAL_STATES, Runtime, load_jobs, load_status, save_status
from .tg import TG, TGError

MIN = dt.timedelta(minutes=1)
HOUR = dt.timedelta(hours=1)
TOOLS = {"chatgpt": "ChatGPT", "gemini": "Gemini", "flow": "Flow"}
ICON = {"new": "⏳", "ready": "⏳", "wait_image": "🎨", "ask_late": "❓", "scheduled": "📅", "live": "✅",
        "done": "✅", "comments": "💬", "cancelled": "🗑", "skipped": "⏭", "missed": "❌", "failed": "❌"}
STATE_TH = {"new": "รอคิว", "ready": "รอลองใหม่", "wait_image": "รอภาพ", "ask_late": "รอตอบว่าจะโพสต์ไหม",
            "scheduled": "ตั้งเวลาแล้ว", "live": "ขึ้นแล้ว", "done": "ขึ้นแล้ว", "comments": "รอคลิป",
            "cancelled": "ยกเลิก", "skipped": "ข้าม", "missed": "พลาด", "failed": "ไม่สำเร็จ"}


def e(text) -> str:
    return util.esc(text)


def short_hash(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def fb_time(t: dt.datetime) -> str:
    """Facebook created_time format, so plain string comparison works."""
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


class Runner:
    def __init__(self):
        self.now = util.now()
        self.rt = Runtime()
        self.tg = TG()
        self.fbs = {}
        self.jobs, self.by_id, self.st, self.saved = [], {}, {}, {}
        self.tg_broken = False
        self.crashed = False

    # ------------------------------------------------------------------ helpers
    def fb(self, page: str) -> FB:
        if page not in self.fbs:
            self.fbs[page] = FB(page)
        return self.fbs[page]

    def say(self, text, buttons=None, reply_to=None, job=None, kind="info", photo=None):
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
            print("telegram:", err, flush=True)
            self.tg_broken = True
            return None
        if job is not None:
            self.rt.map_msg(mid, job.id, kind, util.rel(job.status_path()))
        return mid

    def btn(self, label: str, act: str, job_id: str, **extra):
        return (label, "k:" + self.rt.new_key({"act": act, "job": job_id, **extra}))

    @staticmethod
    def once(st: dict, key: str) -> bool:
        if key in st["notified"]:
            return False
        st["notified"].append(key)
        st["notified"] = st["notified"][-60:]
        return True

    def alert_once(self, key: str, text: str, hours: int = 24 * 7) -> None:
        """Warnings that are not about one job (bad files, missing secrets)."""
        prev = self.rt.data["alerts"].get(key)
        if prev and self.now - util.parse_time(prev["at"]) < dt.timedelta(hours=hours):
            return
        if self.say(text):
            self.rt.data["alerts"][key] = {"at": util.iso(self.now)}

    def log(self, job, st: dict, text: str) -> None:
        st["log"].append(f"{util.iso(self.now)} {text}")
        print(f"[{job.id}] {text}", flush=True)

    def flush(self, job, force=False) -> None:
        st = self.st[job.id]
        snap = util.content_hash({"post": st}) if not force else None
        if force or snap != self.saved.get(job.id):
            save_status(job, st)
            self.saved[job.id] = util.content_hash({"post": st})

    def title(self, job) -> str:
        return f"<b>{e(job.title)}</b>"

    # ------------------------------------------------------------------ main
    def run(self) -> int:
        try:
            if config.RESET_EXAMPLES:
                shutil.rmtree(config.STATUS_DIR, ignore_errors=True)
                print("reset example results", flush=True)
            self.jobs, load_errors = load_jobs(self.now)
            for job in self.jobs:
                self.by_id[job.id] = job
                st = load_status(job)
                if config.EXAMPLES:
                    st.setdefault("base_time", job.data.get("_base_time"))
                self.st[job.id] = st
                self.saved[job.id] = util.content_hash({"post": st})
            print(f"{util.iso(self.now)} mode={'examples' if config.EXAMPLES else 'queue'} "
                  f"dry_run={config.DRY_RUN} jobs={len(self.jobs)}", flush=True)
            for err in load_errors:
                print("file problem:", err, flush=True)
                self.alert_once("file:" + short_hash(err), f"⚠️ ไฟล์งานมีปัญหา ข้ามไฟล์นี้ก่อน\n{e(err)}")
            self.read_telegram()
            order = sorted(self.jobs, key=lambda j: (j.publish_at or self.now, not j.post))
            for job in order:
                try:
                    self.step(job)
                except Exception as err:  # one broken job must not stop the others
                    traceback.print_exc()
                    self.crashed = True
                    st = self.st[job.id]
                    self.log(job, st, f"ERROR {type(err).__name__}: {err}")
                    if self.once(st, "crash:" + short_hash(job.hash, type(err).__name__)):
                        self.say(f"⚠️ ระบบสะดุดตอนทำงาน {self.title(job)} ({e(type(err).__name__)})\n"
                                 "จะลองใหม่รอบถัดไป ถ้าเจอซ้ำ ส่งข้อความนี้ให้ Claude ดู", job=job)
                self.flush(job)
            self.daily_summary()
        except Exception:
            traceback.print_exc()
            self.crashed = True
        finally:
            for job in self.jobs:
                try:
                    self.flush(job)
                except Exception:
                    traceback.print_exc()
            self.rt.save()
        if self.tg_broken:
            print("Telegram did not work this run (check TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)", flush=True)
        return 1 if (self.crashed or self.tg_broken) else 0

    # ------------------------------------------------------------------ Telegram in
    def mine(self, chat_id) -> bool:
        return bool(config.TG_CHAT) and str(chat_id) == str(config.TG_CHAT)

    def read_telegram(self) -> None:
        if not self.tg.ready:
            # setup not finished yet (no Telegram secrets): nothing can reach the owner, nothing to fail loudly about
            print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set yet", flush=True)
            return
        try:
            updates = self.tg.updates(int(self.rt.data["tg_offset"]))
        except TGError as err:
            print("telegram:", err, flush=True)
            self.tg_broken = True
            return
        for u in updates:
            self.rt.data["tg_offset"] = max(int(self.rt.data["tg_offset"]), int(u["update_id"]) + 1)
            try:
                if "callback_query" in u:
                    self.on_button(u["callback_query"])
                elif "message" in u:
                    self.on_message(u["message"])
            except Exception:
                traceback.print_exc()
                self.crashed = True

    def on_message(self, m: dict) -> None:
        if not self.mine((m.get("chat") or {}).get("id")):
            return
        mid = m.get("message_id")
        doc = m.get("document") or {}
        file_id = None
        if m.get("photo"):
            file_id = m["photo"][-1]["file_id"]  # the largest size is last
        elif str(doc.get("mime_type", "")).startswith("image/"):
            file_id = doc.get("file_id")
        text = (m.get("text") or "").strip()
        if file_id:
            ref = self.rt.lookup((m.get("reply_to_message") or {}).get("message_id"))
            if ref:
                self.attach(ref["job"], file_id, mid, ref)
                return
            waiting = [j for j in self.jobs if self.st[j.id]["state"] in ("wait_image", "ask_late")
                       and j.mode == "upload" and not self.st[j.id].get("image")]
            if len(waiting) == 1:
                self.attach(waiting[0].id, file_id, mid, {})
            elif waiting:
                rows = [[self.btn(util.short(f"{util.th_time(j.publish_at)} {j.title}", 40), "pick", j.id,
                                  file=file_id, msg=mid)] for j in waiting[:8]]
                self.say("ภาพนี้ของโพสต์ไหน เลือกได้เลย", rows, reply_to=mid)
            else:
                self.say("ได้ภาพแล้ว แต่ไม่รู้ว่าเป็นของโพสต์ไหน\n"
                         "กด <b>ตอบกลับ (Reply)</b> ที่ข้อความขอภาพหรือภาพตัวอย่างของโพสต์นั้น แล้วส่งภาพอีกครั้ง",
                         reply_to=mid)
            return
        if doc:
            self.say("รับได้แค่ไฟล์ภาพ (jpg / png / webp)", reply_to=mid)
            return
        low = text.lower()
        if low.startswith("/status") or text in ("สถานะ", "งาน"):
            self.say(self.overview(), reply_to=mid)
        elif low.startswith("/start") or low.startswith("/help") or text == "วิธีใช้":
            self.say(HELP, reply_to=mid)

    def on_button(self, q: dict) -> None:
        msg = q.get("message") or {}
        if not self.mine((msg.get("chat") or {}).get("id")):
            self.tg.answer(q.get("id", ""))
            return
        data = str(q.get("data") or "")
        payload = self.rt.data["keys"].get(data[2:]) if data.startswith("k:") else None
        msg_id = msg.get("message_id")
        if not payload:
            self.tg.answer(q.get("id", ""), "ปุ่มนี้หมดอายุแล้ว")
            return
        self.tg.answer(q.get("id", ""), "รับแล้ว")
        self.rt.data["keys"].pop(data[2:], None)
        if msg_id:
            self.tg.clear_buttons(msg_id)
        act = payload.get("act")
        job = self.by_id.get(payload.get("job"))
        if job is None:
            self.say("งานนี้ไม่อยู่ในคิวแล้ว", reply_to=msg_id)
            return
        st = self.st[job.id]
        if act in ("cancel", "skip"):
            self.user_stop(job, st, act, msg_id)
        elif act == "undo":
            if st["state"] in ("cancelled", "skipped") and st.get("by_user"):
                st.update(state="new", by_user=False, object_id="", post_id="")
                self.log(job, st, "brought back by user")
                self.say(f"↩️ เอา {self.title(job)} กลับมาแล้ว ระบบจะทำต่อให้", reply_to=msg_id, job=job)
            else:
                self.say("ทำไม่ได้แล้ว งานนี้เปลี่ยนสถานะไปแล้ว", reply_to=msg_id)
        elif act == "now":
            st["allow_late"] = True
            if st["state"] in ("ask_late", "missed"):
                st["state"] = "new"
            self.log(job, st, "user said post now")
        elif act == "pick":
            self.attach(job.id, payload.get("file"), payload.get("msg"), {})

    def attach(self, job_id: str, file_id: str, msg_id, ref: dict) -> None:
        image = {"file_id": file_id, "msg": msg_id, "at": util.iso(self.now)}
        job = self.by_id.get(job_id)
        if job is None:
            # a job from the other mode (examples <-> real queue) or one that left the queue
            path = config.ROOT / ref.get("status", "") if ref.get("status") else None
            st = util.read_json(path) if path else None
            if isinstance(st, dict) and st.get("state") not in FINAL_STATES | {"live", "done"}:
                st["image"], st["fresh_image"] = image, True
                util.write_json(path, st)
                self.say("📥 ได้ภาพแล้ว จะใช้ตอนรันงานนั้นรอบถัดไป", reply_to=msg_id)
            else:
                self.say("งานของข้อความนั้นปิดไปแล้ว ภาพนี้ไม่ได้ใช้", reply_to=msg_id)
            return
        st = self.st[job_id]
        state = st["state"]
        if state in ("live", "done"):
            self.say(f"{self.title(job)} ขึ้นเพจไปแล้ว เปลี่ยนภาพให้ไม่ได้\nถ้าจะเปลี่ยน ต้องแก้เองที่เพจ", reply_to=msg_id)
            return
        if state in ("cancelled", "skipped"):
            buttons = [[self.btn("↩️ เอากลับมา", "undo", job.id)]] if st.get("by_user") else None
            self.say(f"{self.title(job)} ถูก{STATE_TH[state]}ไปแล้ว ยังไม่ได้ใช้ภาพนี้", buttons, reply_to=msg_id, job=job)
            return
        if state == "scheduled":
            st["replace"] = True
        if state in ("missed", "failed"):
            st["state"], st["attempts"] = "new", 0
        st["image"], st["fresh_image"] = image, True
        self.log(job, st, f"image from telegram msg {msg_id}")

    def user_stop(self, job, st: dict, act: str, msg_id) -> None:
        word = "ยกเลิก" if act == "cancel" else "ข้าม"
        state = st["state"]
        if state in ("live", "done"):
            self.say(f"{self.title(job)} ขึ้นเพจไปแล้ว {word}ไม่ได้ ถ้าจะลบ ลบเองที่เพจ", reply_to=msg_id)
            return
        if state in FINAL_STATES:
            self.say(f"{self.title(job)} {STATE_TH[state]}ไปแล้ว", reply_to=msg_id)
            return
        if state == "scheduled" and not self.remove_scheduled(job, st):
            return
        st.update(state="cancelled" if act == "cancel" else "skipped", by_user=True)
        self.log(job, st, f"{act} by user")
        self.say(f"🗑 {word} {self.title(job)} แล้ว", [[self.btn("↩️ เอากลับมา", "undo", job.id)]],
                 reply_to=msg_id, job=job)

    # ------------------------------------------------------------------ one job, one step
    def step(self, job) -> None:
        st = self.st[job.id]
        if not job.post:
            self.step_comment_job(job, st)
            return
        if job.flag == "cancel":
            self.cancel_from_file(job, st)
            return
        state = st["state"]
        if state == "cancelled" and not st.get("by_user"):
            st["state"] = state = "new"  # the file was switched back from cancel
            self.log(job, st, "file no longer says cancel")
        if state in ("cancelled", "skipped"):
            return
        if state in ("missed", "failed"):
            if st.get("last_hash") and st["last_hash"] != job.hash:
                st.update(state="new", attempts=0)
                state = "new"
                self.log(job, st, "file changed, trying again")
            else:
                return
        st["last_hash"] = job.hash
        if state in ("live", "done"):
            if st.get("hash") and st["hash"] != job.hash and self.once(st, "edited:" + job.hash):
                self.say(f"✏️ ไฟล์ของ {self.title(job)} ถูกแก้หลังโพสต์ขึ้นแล้ว\n"
                         "ระบบไม่แก้โพสต์ที่ขึ้นไปแล้ว ถ้าต้องแก้ ให้แก้เองที่เพจ", job=job)
            if state == "live":
                self.after_live(job, st)
            return
        if state == "scheduled":
            changed = st.get("hash") != job.hash
            if changed or st.get("replace") or job.flag == "hold":
                why = "hold" if job.flag == "hold" else ("new image" if st.get("replace") else "file changed")
                if not self.remove_scheduled(job, st):
                    if st["state"] == "live":
                        self.after_live(job, st)
                    return
                st["state"] = "new"
                st.pop("replace", None)
                self.log(job, st, f"took the scheduled post back ({why})")
                if why == "file changed" and self.once(st, "resched:" + job.hash):
                    self.say(f"✏️ ไฟล์ของ {self.title(job)} ถูกแก้ ตั้งเวลาใหม่ให้", job=job)
            else:
                self.check_live(job, st)
                if st["state"] == "live":
                    self.after_live(job, st)
                return
        if job.flag == "hold":
            if self.once(st, "hold:" + job.hash):
                self.log(job, st, "on hold")
            return
        if job.mode == "upload" and not st.get("image"):
            self.wait_for_image(job, st)
            return
        self.go(job, st)

    def cancel_from_file(self, job, st: dict) -> None:
        state = st["state"]
        if state == "cancelled":
            return
        if state in ("live", "done"):
            if self.once(st, "cancel_live"):
                self.say(f"⚠️ ไฟล์สั่งยกเลิก {self.title(job)} แต่โพสต์ขึ้นไปแล้ว ถ้าจะลบ ลบเองที่เพจ", job=job)
            return
        if state == "scheduled" and not self.remove_scheduled(job, st):
            return
        told = bool(st.get("request_msg") or st.get("preview_msg"))
        st.update(state="cancelled", by_user=False)
        self.log(job, st, "cancelled in file")
        if told:
            self.say(f"🗑 ยกเลิก {self.title(job)} แล้ว (สั่งในไฟล์งาน)", job=job)

    # ---------------- waiting for a photo made by hand
    def wait_for_image(self, job, st: dict) -> None:
        give_up_at = job.publish_at + dt.timedelta(hours=config.WAIT_IMAGE_UNTIL_HOURS)
        req_hash = short_hash(job.prompt, job.tool, job.tool_note)
        if self.now > give_up_at and not st.get("request_msg"):
            st["state"] = "missed"
            self.log(job, st, "came in too late, never asked for the image")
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
            self.log(job, st, "no image in time")
            self.say(f"❌ ไม่ได้ภาพของ {self.title(job)} ทันเวลา ข้ามโพสต์นี้ไปแล้ว\n"
                     "ถ้ายังอยากโพสต์ ตอบกลับข้อความนี้ด้วยภาพ ระบบจะถามก่อนโพสต์", job=job, kind="missed")

    def request_image(self, job, st: dict, again=False) -> None:
        tool = TOOLS.get(job.tool.lower(), job.tool or "ChatGPT")
        deadline = job.publish_at - MIN * config.SCHEDULE_MIN_LEAD_MIN
        head = [f"🎨 <b>ขอภาพ</b>{' (แก้ prompt แล้ว)' if again else ''} · {e(job.page_name)}",
                self.title(job),
                f"โพสต์ {util.th_time(job.publish_at)} · ส่งภาพก่อน {deadline:%H:%M} น.",
                f"ทำใน <b>{e(tool)}</b>" + (f" · {e(job.tool_note)}" if job.tool_note else "")]
        if job.template != "none":
            head.append("ระบบจะวางตัวหนังสือบนภาพให้เอง")
        tail = "👉 ทำเสร็จแล้ว กด <b>ตอบกลับ (Reply)</b> ข้อความนี้ แล้วแนบภาพ (ส่งแบบไฟล์จะชัดกว่า)"
        prompt_block = f"<b>Prompt</b> (แตะกล่องเพื่อคัดลอก)\n<pre>{e(job.prompt)}</pre>" if job.prompt else ""
        buttons = [[self.btn("⏭ ข้ามโพสต์นี้", "skip", job.id)]]
        text = "\n".join(head) + ("\n\n" + prompt_block if prompt_block else "") + "\n\n" + tail
        if len(text) <= 3900:
            mid = self.say(text, buttons, job=job, kind="request")
        else:  # very long prompt: header first, then the prompt in pieces
            mid = self.say("\n".join(head) + "\n\n" + tail, buttons, job=job, kind="request")
            chunk = 3500
            for i in range(0, len(job.prompt), chunk):
                self.say(f"<pre>{e(job.prompt[i:i + chunk])}</pre>", reply_to=mid, job=job, kind="request")
        if mid:
            st["request_msg"] = mid
            st["request_at"] = util.iso(self.now)
            st["request_hash"] = short_hash(job.prompt, job.tool, job.tool_note)
            self.log(job, st, "asked for the image")

    # ---------------- going to Facebook
    def go(self, job, st: dict) -> None:
        fresh = st.pop("fresh_image", False)
        lead = job.publish_at - self.now
        if lead > dt.timedelta(days=29):
            st["state"] = "ready"
            return
        if lead >= MIN * config.SCHEDULE_MIN_LEAD_MIN:
            when = job.publish_at
        elif lead >= -MIN * config.LATE_GRACE_MIN or st.get("allow_late"):
            when = None  # post right now
        else:
            late_by = self.now - job.publish_at
            if st["state"] == "ask_late" and not fresh:
                if late_by > dt.timedelta(hours=24):
                    st["state"] = "missed"
                    self.log(job, st, "no answer to the late question")
                return
            if fresh or late_by <= dt.timedelta(hours=config.WAIT_IMAGE_UNTIL_HOURS):
                st["state"] = "ask_late"
                hours, mins = divmod(int(late_by.total_seconds() // 60), 60)
                late_txt = f"{hours} ชม. {mins} นาที" if hours else f"{mins} นาที"
                self.say(f"⌛ {self.title(job)} ({e(job.page_name)}) เลยเวลาโพสต์ {util.th_time(job.publish_at)} "
                         f"มา {late_txt} แล้ว\nจะโพสต์ตอนนี้เลยไหม",
                         [[self.btn("✅ โพสต์เลย", "now", job.id), self.btn("⏭ ข้าม", "skip", job.id)]],
                         job=job, kind="ask")
                self.log(job, st, "asked whether to post late")
                return
            st["state"] = "missed"
            self.log(job, st, "too late")
            self.say(f"❌ {self.title(job)} เลยเวลาโพสต์นานเกินไป ข้ามไปแล้ว", job=job)
            return
        jpeg = self.build(job, st)
        if jpeg is False:
            return
        self.publish(job, st, jpeg, when)

    def build(self, job, st: dict):
        """Final image bytes, None for a text-only post, or False when it failed (already reported)."""
        if job.mode == "none" and not st.get("image"):
            return None
        try:
            if st.get("image"):
                data = self.tg.download(st["image"]["file_id"])
            else:
                data = media.download(job.url)
            jpeg = media.prepare(data, job.template, job.card, job.fit)
        except (MediaError, TGError) as err:
            st["state"] = "ready"
            self.log(job, st, f"image problem: {err}")
            src = (st.get("image") or {}).get("file_id") or job.url
            if self.once(st, "media:" + short_hash(job.hash, src)):
                extra = "\nหรือส่งภาพมาแทน: กด <b>ตอบกลับ</b> ข้อความนี้แล้วแนบภาพ" if not st.get("image") else ""
                self.say(f"⚠️ ทำภาพของ {self.title(job)} ไม่ได้: {e(err)}\nจะลองใหม่รอบถัดไป{extra}",
                         job=job, kind="media_error")
            return False
        path = config.RENDERED_DIR / f"{job.id}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        return jpeg

    def publish(self, job, st: dict, jpeg, when) -> None:
        fb = self.fb(job.page)
        ts = int(when.timestamp()) if when else None
        if config.DRY_RUN:
            res = {"object_id": f"dry-{job.id}", "post_id": f"dry-{job.id}"}
        else:
            if not fb.ready:
                st["state"] = "ready"
                self.alert_once("secrets:" + job.page,
                                f"⚠️ ยังไม่ได้ใส่ FB_PAGE_ID_{job.page.upper()} / FB_PAGE_TOKEN_{job.page.upper()} "
                                f"ของ {e(job.page_name)} ใน GitHub Secrets โพสต์ของเพจนี้เลยยังไม่ออก", hours=12)
                return
            try:
                if jpeg:
                    res = fb.create_photo(jpeg, job.message, ts)
                else:
                    res = fb.create_text(job.message, ts)
            except FBError as err:
                self.fb_failed(job, st, err)
                return
        st.update(state="scheduled" if ts else "live", object_id=res["object_id"], post_id=res["post_id"],
                  hash=job.hash, publish_ts=ts, posted_at=util.iso(self.now), dry=config.DRY_RUN, attempts=0,
                  link="")
        st.pop("allow_late", None)
        if not ts:
            st["live_at"] = util.iso(self.now)
        self.log(job, st, ("scheduled for " + util.iso(when)) if ts else "posted now")
        self.flush(job, force=True)  # write it down at once so a crash later cannot post it twice
        self.preview(job, st, jpeg, when)
        if not ts:
            self.after_live(job, st)  # posted right now: its comments can go too

    def fb_failed(self, job, st: dict, err: FBError) -> None:
        st["attempts"] = int(st.get("attempts") or 0) + 1
        st["state"] = "ready"
        st["errors"].append(f"{util.iso(self.now)} {err}")
        self.log(job, st, f"facebook error: {err}")
        if err.code == 190:
            self.alert_once("token:" + job.page,
                            f"🔑 token ของ {e(job.page_name)} ใช้ไม่ได้แล้ว (หมดอายุหรือถูกยกเลิก)\n"
                            "ทำขั้น 3.4–3.6 ในคู่มือใหม่ แล้วใส่ token ใหม่ใน GitHub Secrets", hours=12)
        if st["attempts"] >= config.MAX_FB_ATTEMPTS:
            st["state"] = "failed"
            self.say(f"❌ โพสต์ {self.title(job)} ไม่สำเร็จ {st['attempts']} ครั้ง หยุดลองแล้ว\n{e(err)}", job=job)
        elif self.once(st, "fberr:" + short_hash(job.hash, err.code)):
            self.say(f"⚠️ ส่ง {self.title(job)} ขึ้น Facebook ไม่สำเร็จ จะลองใหม่รอบถัดไป\n{e(err)}", job=job)

    def preview(self, job, st: dict, jpeg, when) -> None:
        head = (f"📅 <b>ตั้งเวลาแล้ว</b> · {e(job.page_name)} · {util.th_time(when)}" if when
                else f"✅ <b>โพสต์แล้ว</b> · {e(job.page_name)}")
        body = e(util.short(job.message, 480))
        tips = "\n\n↩️ อยากเปลี่ยนภาพ: ตอบกลับข้อความนี้ด้วยภาพใหม่" if (when and jpeg) else ""
        text = f"{head}\n{self.title(job)}\n\n{body}{tips}"
        buttons = [[self.btn("🗑 ยกเลิกโพสต์นี้", "cancel", job.id)]] if when else None
        photo = config.RENDERED_DIR / f"{job.id}.jpg" if jpeg else None
        mid = self.say(text, buttons, job=job, kind="preview", photo=photo)
        if mid:
            st["preview_msg"] = mid

    def remove_scheduled(self, job, st: dict) -> bool:
        """Take a scheduled post off Facebook. False if it could not (or it is already live)."""
        if not st.get("dry"):
            fb = self.fb(job.page)
            try:
                info = fb.post_info(st.get("post_id") or st.get("object_id"))
            except FBError:
                info = {}
            if info.get("published"):
                st.update(state="live", link=info.get("link", ""), live_at=util.iso(self.now))
                self.log(job, st, "too late to take back, already live")
                self.say(f"⚠️ ถอน {self.title(job)} ไม่ทัน โพสต์ขึ้นเพจไปแล้ว ถ้าจะลบ ลบเองที่เพจ", job=job)
                return False
            gone, last = False, None
            for oid in [x for x in (st.get("post_id"), st.get("object_id")) if x]:
                try:
                    fb.delete(oid)
                    gone = True
                    break
                except FBError as err:
                    last = err
            if not gone:
                self.log(job, st, f"could not delete scheduled post: {last}")
                if self.once(st, "delfail:" + short_hash(st.get("post_id"))):
                    self.say(f"⚠️ ถอนโพสต์ตั้งเวลาของ {self.title(job)} ไม่ได้: {e(last)}\n"
                             "ลบเองได้ที่ Meta Business Suite → โพสต์ที่ตั้งเวลาไว้", job=job)
                return False
        self.log(job, st, "scheduled post removed")
        st.update(object_id="", post_id="", publish_ts=None)
        return True

    def check_live(self, job, st: dict) -> None:
        at = dt.datetime.fromtimestamp(st["publish_ts"], config.TZ) if st.get("publish_ts") else job.publish_at
        if self.now < at + MIN:
            return
        if st.get("dry"):
            st.update(state="live", live_at=util.iso(at))
            return
        try:
            info = self.fb(job.page).post_info(st.get("post_id") or st.get("object_id"))
        except FBError as err:
            self.log(job, st, f"could not check if live: {err}")
            return
        if info["published"] is not False:  # True, or Facebook did not say
            st.update(state="live", link=info["link"], live_at=util.iso(self.now))
            self.log(job, st, "live")
            return
        late = self.now - at
        if late > MIN * config.PUBLISH_CHECK_ALERT_MIN and self.once(st, "notlive:" + str(st.get("publish_ts"))):
            self.say(f"⚠️ ถึงเวลาแล้วแต่ {self.title(job)} ยังไม่ขึ้นเพจ\n"
                     "เช็กได้ที่ Meta Business Suite → โพสต์ที่ตั้งเวลาไว้", job=job)
        if late > dt.timedelta(hours=24):
            st["state"] = "failed"
            self.log(job, st, "never went live")

    # ---------------- comments
    def after_live(self, job, st: dict) -> None:
        if not st.get("link") and not st.get("dry") and st.get("post_id"):
            try:
                st["link"] = self.fb(job.page).post_info(st["post_id"]).get("link", "")
            except FBError:
                pass
        if self.comments(job, st):
            st["state"] = "done"

    def step_comment_job(self, job, st: dict) -> None:
        if job.flag == "cancel":
            if st["state"] != "cancelled":
                st["state"] = "cancelled"
                self.log(job, st, "cancelled in file")
            return
        if st["state"] in ("cancelled",) and job.flag != "cancel":
            st["state"] = "new"
        if st["state"] in ("done",) or job.flag == "hold":
            return
        st["state"] = "comments"
        if self.comments(job, st):
            st["state"] = "done"

    def comments(self, job, st: dict) -> bool:
        """Try every pending comment. True when all of them are finished."""
        finished = True
        for c, cs in zip(job.comments, st["comments"]):
            if cs.get("state") in ("done", "gave_up"):
                continue
            self.try_comment(job, st, c, cs)
            if cs.get("state") not in ("done", "gave_up"):
                finished = False
        return finished

    def video_since(self, job) -> str:
        try:
            day = dt.datetime.strptime(job.date_key, "%Y-%m-%d").replace(tzinfo=config.TZ)
            return fb_time(day - dt.timedelta(days=2))
        except ValueError:
            return fb_time(self.now - dt.timedelta(days=7))

    def find_video(self, job, words: list[str]):
        if config.EXAMPLES:  # pretend the clip is already on the page
            return {"id": "example-video", "link": "https://www.facebook.com/reel/EXAMPLE"}
        if not self.fb(job.page).ready:
            return None
        return self.fb(job.page).find_video(words, self.video_since(job))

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
                ost["link"] = self.fb(other.page).post_info(ost["post_id"]).get("link", "")
            except FBError:
                return None
        return ost.get("link") or None

    def resolve(self, job, refs: list[str]):
        """(link, missing-text). refs = ['job:<id>'] or words a clip caption must contain."""
        jobs = [r[4:] for r in refs if r.startswith("job:")]
        words = [r for r in refs if not r.startswith("job:")]
        if jobs:
            link = self.job_link(jobs[0])
            return (link, None) if link else (None, f"โพสต์ {jobs[0]} ขึ้นเพจ")
        v = self.find_video(job, words)
        return (v["link"], None) if v else (None, "คลิปที่มีคำว่า " + " + ".join(words))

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
            target = st.get("post_id") or st.get("object_id")
        link = c["link"]
        if c["link_to"]:
            found, missing = self.resolve(job, c["link_to"])
            link = found or link
            if missing:
                need.append(missing)
        if c["wait_for"]:
            _, missing = self.resolve(job, c["wait_for"])
            if missing:
                need.append(missing)
        if need:
            cs["waiting"] = need
            if self.now - util.parse_time(cs["since"]) > dt.timedelta(hours=config.COMMENT_GIVE_UP_HOURS):
                cs["state"] = "gave_up"
                self.log(job, st, "comment gave up: " + "; ".join(need))
                self.say(f"💬 เลิกรอคอมเมนต์ของ {self.title(job)} แล้ว (รอครบ {config.COMMENT_GIVE_UP_HOURS} ชม.)\n"
                         f"ยังไม่เจอ: {e('; '.join(need))}", job=job)
            return
        text = c["text"]
        if link:
            text = text.replace("{link}", link) if "{link}" in text else (text.rstrip() + "\n" + link).strip()
        if config.DRY_RUN or st.get("dry") or str(target).startswith("dry-"):
            cid = "dry-comment"
        else:
            try:
                cid = self.fb(job.page).comment(target, text)
            except FBError as err:
                cs["attempts"] = int(cs.get("attempts") or 0) + 1
                self.log(job, st, f"comment error: {err}")
                if err.code == 190:
                    self.alert_once("token:" + job.page,
                                    f"🔑 token ของ {e(job.page_name)} ใช้ไม่ได้แล้ว ทำขั้น 3.4–3.6 ในคู่มือใหม่", hours=12)
                if cs["attempts"] >= config.MAX_FB_ATTEMPTS:
                    cs["state"] = "gave_up"
                    self.say(f"❌ คอมเมนต์ใต้ {self.title(job)} ไม่สำเร็จ\n{e(err)}", job=job)
                return
        cs.update(state="done", id=cid, at=util.iso(self.now), target=str(target))
        cs.pop("waiting", None)
        self.log(job, st, f"commented on {target}")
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
        extra = ""
        pending = [cs for cs in st["comments"][:len(job.comments)] if cs.get("state") not in ("done", "gave_up")]
        if job.comments and state in ("live", "comments") and pending:
            extra = f" · 💬 รอ {len(pending)}"
        label = STATE_TH.get(state, state)
        if not job.post and state == "done":
            label = "คอมเมนต์แล้ว"
        return f"{ICON.get(state, '•')} {when} {e(util.short(job.title, 45))} — {label}{extra}{link}"

    def overview(self) -> str:
        today = self.now.date()
        out = [f"📋 <b>งานในคิว</b> ({util.th_time(self.now)})"]
        for day, label in ((today, "วันนี้"), (today + dt.timedelta(days=1), "พรุ่งนี้")):
            rows = [j for j in self.jobs if (j.publish_at or self.now).date() == day]
            if not rows:
                continue
            out.append(f"\n<b>{label}</b>")
            for page, name in config.PAGES.items():
                mine = sorted([j for j in rows if j.page == page], key=lambda j: j.publish_at or self.now)
                if mine:
                    out.append(f"<i>{e(name)}</i>")
                    out.extend(self.line(j) for j in mine)
        if len(out) == 1:
            out.append("ยังไม่มีงาน")
        return "\n".join(out)

    def daily_summary(self) -> None:
        if config.EXAMPLES:
            return
        today = self.now.strftime("%Y-%m-%d")
        if self.now.hour < config.SUMMARY_HOUR or self.rt.data.get("summary_date") == today:
            return
        rows = [j for j in self.jobs if (j.publish_at or self.now).date() == self.now.date()]
        tomorrow = [j for j in self.jobs if j.publish_at and j.publish_at.date() == self.now.date() + dt.timedelta(days=1)]
        if not rows and not tomorrow:
            self.rt.data["summary_date"] = today
            return
        out = [f"🌙 <b>สรุปวันที่ {util.th_date(self.now)}</b>"]
        for page, name in config.PAGES.items():
            mine = sorted([j for j in rows if j.page == page], key=lambda j: j.publish_at or self.now)
            if mine:
                out.append(f"\n<i>{e(name)}</i>")
                out.extend(self.line(j) for j in mine)
        if tomorrow:
            sched = sum(1 for j in tomorrow if self.st[j.id]["state"] == "scheduled")
            wait = sum(1 for j in tomorrow if self.st[j.id]["state"] == "wait_image")
            out.append(f"\n<b>พรุ่งนี้</b> {len(tomorrow)} งาน · ตั้งเวลาแล้ว {sched}" + (f" · 🎨 รอภาพ {wait}" if wait else ""))
        if self.say("\n".join(out)):
            self.rt.data["summary_date"] = today


HELP = """🤖 <b>Beat Autopost</b>
• ข้อความ 🎨 ขอภาพ → ทำภาพ แล้วกด <b>ตอบกลับ (Reply)</b> ข้อความนั้นพร้อมแนบภาพ
• ภาพตัวอย่าง 📅 → กด 🗑 เพื่อยกเลิก หรือตอบกลับด้วยภาพใหม่เพื่อเปลี่ยนภาพ
• พิมพ์ /status ดูงานวันนี้และพรุ่งนี้
ระบบเช็กทุก ~30 นาที ข้อความที่ส่งมาจะได้คำตอบในรอบถัดไป"""
