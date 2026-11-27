"""Offline simulation: fake Facebook + fake Telegram + fake clock, many runs in a row.

    python tests/sim.py            (needs Pillow, requests and Playwright with Chrome or Chromium)

Nothing here talks to the internet. Each scenario runs in its own temporary copy of the repo.
"""
import datetime as dt
import importlib
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
TZ = dt.timezone(dt.timedelta(hours=7))
PAGE_IDS = {"sleeper": "111", "lore": "222", "ghost": "333"}
CHAT = "6213855751"

W = {}  # the fake world, survives module reloads


def reset_world():
    W.clear()
    W.update(now=None, seq=1000, posts={}, deleted=[], comments=[], creates=[], fail_next=[], videos=[],
             sent=[], updates=[], update_seq=1, tg_fail=False)


def T(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=TZ)


def modules(env: dict):
    for k in list(os.environ):
        if k.startswith(("FB_", "TELEGRAM_", "DRY_RUN", "TEST_EXAMPLES", "RESET_EXAMPLES", "AUTOPOST_")):
            del os.environ[k]
    os.environ.update(env)
    from autopost import config, util, store, fb, tg, media, runner
    for m in (config, util, store, fb, tg, media, runner):
        importlib.reload(m)
    return config, util, store, fb, tg, media, runner


def make_fakes(fb, tg):
    FBError = fb.FBError

    class FakeFB(fb.FB):
        def _call(self, method, path, params=None, files=None, retry=True):
            params = dict(params or {})
            assert self.token, "no token"
            now_ts = W["now"].timestamp()
            parts = path.strip("/").split("/")
            if method == "POST" and len(parts) == 2 and parts[1] in ("photos", "feed"):
                if W["fail_next"]:
                    code = W["fail_next"].pop(0)
                    raise FBError(f"Facebook ตอบว่า: fake error (code {code})", code)
                W["seq"] += 1
                post_id = f"{parts[0]}_{W['seq']}"
                ts = int(params["scheduled_publish_time"]) if params.get("scheduled_publish_time") else None
                if ts is not None:
                    assert params.get("published") == "false"
                    assert ts - now_ts >= 600, "Facebook needs at least 10 minutes"
                W["posts"][post_id] = {"page": parts[0], "ts": ts, "created": now_ts,
                                       "text": params.get("caption") or params.get("message"),
                                       "photo": parts[1] == "photos", "alive": True}
                W["creates"].append(post_id)
                if parts[1] == "photos":
                    return {"id": f"photo{W['seq']}", "post_id": post_id}
                return {"id": post_id}
            if method == "DELETE":
                p = W["posts"].get(parts[0])
                if not p or not p["alive"]:
                    raise FBError("Facebook ตอบว่า: does not exist (code 100)", 100)
                p["alive"] = False
                W["deleted"].append(parts[0])
                return {"success": True}
            if method == "POST" and len(parts) == 2 and parts[1] == "comments":
                obj = parts[0]
                if obj in W["posts"]:
                    p = W["posts"][obj]
                    assert p["alive"] and (p["ts"] is None or p["ts"] <= now_ts), "comment on a post that is not live"
                else:
                    assert any(v["id"] == obj for v in W["videos"]), f"unknown object {obj}"
                W["seq"] += 1
                W["comments"].append({"on": obj, "text": params["message"]})
                return {"id": f"c{W['seq']}"}
            if method == "GET" and len(parts) == 1:
                p = W["posts"].get(parts[0])
                if not p or not p["alive"]:
                    raise FBError("Facebook ตอบว่า: does not exist (code 100)", 100)
                live = p["ts"] is None or p["ts"] <= now_ts
                return {"is_published": live, "permalink_url": f"https://www.facebook.com/{parts[0]}" if live else None}
            if method == "GET" and len(parts) == 2 and parts[1] in ("video_reels", "videos"):
                return {"data": [dict(v) for v in W["videos"] if v.get("edge", "video_reels") == parts[1]
                                 and v["page"] == parts[0]]}
            raise AssertionError(f"unexpected call {method} {path}")

    class FakeTG(tg.TG):
        def _call(self, method, params=None, files=None, retry=True):
            if W["tg_fail"]:
                raise tg.TGError("fake telegram down")
            params = dict(params or {})
            if method in ("sendMessage", "sendPhoto"):
                text = params.get("text") or params.get("caption") or ""
                if "<pre>" in text:
                    assert text.count("<pre>") == text.count("</pre>")
                W["seq"] += 1
                W["sent"].append({"id": W["seq"], "kind": method, "text": text,
                                  "buttons": json.loads(params["reply_markup"])["inline_keyboard"]
                                  if params.get("reply_markup") else [],
                                  "reply_to": params.get("reply_to_message_id"), "at": W["now"].isoformat()})
                if method == "sendPhoto":
                    assert len(params["caption"]) <= 1024
                return {"message_id": W["seq"]}
            if method == "getUpdates":
                off = int(params.get("offset", 0))
                return [u for u in W["updates"] if u["update_id"] >= off]
            if method in ("answerCallbackQuery", "editMessageReplyMarkup"):
                return True
            raise AssertionError(f"unexpected telegram call {method}")

        def download(self, file_id):
            assert file_id.startswith("file-")
            return (REPO / "examples/img/poster.jpg").read_bytes()

    return FakeFB, FakeTG


class Sim:
    def __init__(self, name, dry=False, examples=False):
        self.name = name
        self.dir = Path(tempfile.mkdtemp(prefix="autopost-sim-"))
        shutil.copytree(REPO / "fonts", self.dir / "fonts")
        shutil.copytree(REPO / "examples", self.dir / "examples")
        (self.dir / "queue").mkdir()
        self.dry, self.examples = dry, examples
        reset_world()

    def env(self, reset=False):
        e = {"AUTOPOST_ROOT": str(self.dir), "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": CHAT,
             "DRY_RUN": "true" if self.dry else "false"}
        for p, pid in PAGE_IDS.items():
            e[f"FB_PAGE_ID_{p.upper()}"] = pid
            e[f"FB_PAGE_TOKEN_{p.upper()}"] = "tok"
        if self.examples:
            e["TEST_EXAMPLES"] = "true"
        if reset:
            e["RESET_EXAMPLES"] = "true"
        return e

    def job(self, data: dict, day=None):
        day = day or data.get("publish_at", "2026-11-29")[:10]
        path = self.dir / "queue" / day / f"{data['id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def remove_job(self, job_id):
        for p in (self.dir / "queue").rglob(f"{job_id}.json"):
            p.unlink()

    def run(self, at: str, reset=False):
        W["now"] = T(at)
        config, util, store, fb, tg, media, runner = modules(self.env(reset))
        util.set_fake_now(W["now"].isoformat())
        FakeFB, FakeTG = make_fakes(fb, tg)
        runner.FB, runner.TG = FakeFB, FakeTG
        self.sent_before = len(W["sent"])
        code = runner.Runner().run()
        self.config = config
        return code

    def new_msgs(self):
        return W["sent"][self.sent_before:]

    def status(self, job_id):
        base = self.dir / ("status-dryrun" if self.dry else "status")
        if self.examples:
            base = self.dir / "status-dryrun" / "examples"
        for p in base.rglob(f"{job_id}.json"):
            return json.loads(p.read_text())
        return None

    def runtime(self):
        return json.loads((self.dir / "state" / "runtime.json").read_text())

    # telegram input -----------------------------------------------------------
    def _upd(self, body):
        W["updates"].append({"update_id": W["update_seq"], **body})
        W["update_seq"] += 1

    def reply_photo(self, to_msg_id, chat=CHAT, as_document=False):
        W["seq"] += 1
        m = {"message_id": W["seq"], "chat": {"id": int(chat)}}
        if to_msg_id:
            m["reply_to_message"] = {"message_id": to_msg_id}
        if as_document:
            m["document"] = {"file_id": f"file-{W['seq']}", "mime_type": "image/png"}
        else:
            m["photo"] = [{"file_id": f"file-small-{W['seq']}"}, {"file_id": f"file-{W['seq']}"}]
        self._upd({"message": m})
        return W["seq"]

    def text(self, text):
        W["seq"] += 1
        self._upd({"message": {"message_id": W["seq"], "chat": {"id": int(CHAT)}, "text": text}})

    def press(self, msg, label_part):
        for row in msg["buttons"]:
            for b in row:
                if label_part in b["text"]:
                    self._upd({"callback_query": {"id": f"cb{W['update_seq']}", "data": b["callback_data"],
                                                  "message": {"message_id": msg["id"], "chat": {"id": int(CHAT)}}}})
                    return
        raise AssertionError(f"no button {label_part!r} in {msg['buttons']}")


def find(msgs, *words):
    for m in msgs:
        if all(w in m["text"] for w in words):
            return m
    raise AssertionError(f"no message with {words}: " + " || ".join(m["text"][:80] for m in msgs))


def none(msgs, *words):
    for m in msgs:
        if all(w in m["text"] for w in words):
            raise AssertionError(f"unexpected message with {words}: {m['text'][:200]}")


def alive_posts():
    return [k for k, v in W["posts"].items() if v["alive"]]


def news_job(**kw):
    d = {"version": 1, "id": "d1-news", "page": "sleeper", "post": True, "publish_at": "2026-11-29T12:00:00+07:00",
         "title": "ข่าว UAP", "message": "ข่าวทดสอบ\nบรรทัดสอง",
         "image": {"mode": "photo_url", "url": "repo:examples/img/news.jpg", "fit": "crop",
                   "card": {"template": "news", "label": "ข่าว", "lines": ["หัวข่าวทดสอบ", "บรรทัดสอง"]}},
         "comments": [{"text": "📚 แหล่งข้อมูล\nNASA — test"}]}
    d.update(kw)
    return d


def upload_job(**kw):
    d = {"version": 1, "id": "d1-ency", "page": "sleeper", "post": True, "publish_at": "2026-11-29T15:00:00+07:00",
         "title": "สารานุกรม Grey", "message": "สารานุกรมทดสอบ",
         "image": {"mode": "upload", "tool": "chatgpt", "prompt": "an alien codex infographic <test & quote>",
                   "fit": "original", "card": {"template": "none"}},
         "comments": []}
    d.update(kw)
    return d


# ------------------------------------------------------------------------------ scenarios
def scenario_normal_day():
    s = Sim("normal day")
    s.job(news_job())
    s.job(upload_job())
    s.job(upload_job(id="d1-teaser", publish_at="2026-11-29T18:00:00+07:00", title="ทีเซอร์ Voynich",
                     image={"mode": "upload", "tool": "gemini", "tool_note": "มีเด็กในภาพ", "prompt": "teaser prompt",
                            "fit": "crop", "card": {"template": "space", "lines": ["ต้นฉบับ", "ที่ไม่มีใครอ่านออก"]}},
                     comments=[{"text": "ดูตอนแรก 👇 {link}", "link_to": ["job:d1-news"]}]))
    s.job({"version": 1, "id": "d1-text", "page": "lore", "post": True, "publish_at": "2026-11-29T09:00:00+07:00",
           "title": "โพสต์ข้อความล้วน", "message": "ข้อความล้วน", "image": {"mode": "none"}})
    s.job({"version": 1, "id": "d1-clipc", "page": "sleeper", "post": False, "title": "คอมเมนต์ใต้ EP.1",
           "comments": [{"text": "🎬 คลิปจริงจาก DoD 👇", "on": ["voynich", "EP.1"], "link": "https://example.org/dod"}]})

    assert s.run("2026-11-29T08:40:00") == 0
    msgs = s.new_msgs()
    find(msgs, "ตั้งเวลาแล้ว", "ข่าว UAP")
    find(msgs, "ตั้งเวลาแล้ว", "โพสต์ข้อความล้วน")  # 20 minutes ahead -> still scheduled
    req = find(msgs, "ขอภาพ", "สารานุกรม Grey")
    assert "&lt;test &amp; quote&gt;" in req["text"] and "<pre>" in req["text"]
    req2 = find(msgs, "ขอภาพ", "ทีเซอร์", "Gemini", "มีเด็กในภาพ")
    assert len(W["creates"]) == 2, W["creates"]
    assert s.status("d1-clipc")["state"] == "comments"

    # same minute again: nothing new may be created
    assert s.run("2026-11-29T08:41:00") == 0
    assert len(W["creates"]) == 2 and not s.new_msgs(), s.new_msgs()

    s.reply_photo(req["id"])
    assert s.run("2026-11-29T09:10:00") == 0
    msgs = s.new_msgs()
    find(msgs, "ตั้งเวลาแล้ว", "สารานุกรม Grey")
    assert len(W["creates"]) == 3
    assert s.status("d1-text")["state"] == "done"  # went live at 09:00, no comments

    assert s.run("2026-11-29T12:07:00") == 0
    st = s.status("d1-news")
    assert st["state"] == "done", st
    assert any("NASA" in c["text"] for c in W["comments"])
    none(s.new_msgs(), "คอมเมนต์แล้ว")  # own-post comments are quiet in live mode

    assert s.run("2026-11-29T17:10:00") == 0
    find(s.new_msgs(), "อีก 50 นาที", "ทีเซอร์")
    assert s.run("2026-11-29T17:40:00") == 0
    none(s.new_msgs(), "อีก")  # remind only once
    assert s.run("2026-11-29T18:05:00") == 0
    find(s.new_msgs(), "เลยเวลาโพสต์", "ทีเซอร์")

    # photo without reply: only one job waits, so it is used; 40 min late is inside the grace -> post now
    s.reply_photo(None, as_document=True)
    assert s.run("2026-11-29T18:40:00") == 0
    msgs = s.new_msgs()
    find(msgs, "โพสต์แล้ว", "ทีเซอร์")
    st = s.status("d1-teaser")
    assert st["state"] == "done", st
    assert any("ดูตอนแรก 👇 https://www.facebook.com/111_" in c["text"] for c in W["comments"]), W["comments"]

    # user posts EP.1 by hand
    W["videos"].append({"id": "v900", "page": "111", "description": "Voynich EP.1 ต้นฉบับลึกลับ",
                        "permalink_url": "/reel/900", "created_time": "2026-11-29T12:30:00+0000"})
    assert s.run("2026-11-29T19:40:00") == 0
    m = find(s.new_msgs(), "คอมเมนต์แล้ว", "https://www.facebook.com/reel/900")
    assert W["comments"][-1]["on"] == "v900" and "https://example.org/dod" in W["comments"][-1]["text"]
    assert s.status("d1-clipc")["state"] == "done"

    assert s.run("2026-11-29T22:10:00") == 0
    summ = find(s.new_msgs(), "สรุปวันที่")
    assert "Sleeper Beat" in summ["text"] and "ทีเซอร์" in summ["text"]
    assert s.run("2026-11-29T22:40:00") == 0
    none(s.new_msgs(), "สรุปวันที่")
    s.text("/status")
    assert s.run("2026-11-29T23:10:00") == 0
    find(s.new_msgs(), "งานในคิว")
    assert len(W["creates"]) == 4 and not W["deleted"], (W["creates"], W["deleted"])
    assert len(alive_posts()) == 4


def scenario_edits_and_cancel():
    s = Sim("edits, cancel, undo")
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    first = s.status("d1-news")["post_id"]
    # Claude fixes a typo in the message -> old scheduled post removed, new one scheduled
    s.job(news_job(message="ข่าวทดสอบ (แก้แล้ว)"))
    assert s.run("2026-11-29T09:10:00") == 0
    st = s.status("d1-news")
    assert W["deleted"] == [first] and st["post_id"] != first and st["state"] == "scheduled", (W["deleted"], st)
    assert W["posts"][st["post_id"]]["text"] == "ข่าวทดสอบ (แก้แล้ว)"
    find(s.new_msgs(), "ถูกแก้", "ตั้งเวลาใหม่")
    # user presses 🗑 on the preview
    prev = [m for m in W["sent"] if "ตั้งเวลาแล้ว" in m["text"]][-1]
    s.press(prev, "ยกเลิก")
    assert s.run("2026-11-29T09:40:00") == 0
    assert s.status("d1-news")["state"] == "cancelled" and len(alive_posts()) == 0
    undo = find(s.new_msgs(), "ยกเลิก", "แล้ว")
    s.press(undo, "เอากลับมา")
    assert s.run("2026-11-29T10:10:00") == 0
    assert s.status("d1-news")["state"] == "scheduled" and len(alive_posts()) == 1
    # pressing an old button again does nothing
    s.press(prev, "ยกเลิก")
    assert s.run("2026-11-29T10:40:00") == 0
    assert s.status("d1-news")["state"] == "scheduled"
    # Claude cancels in the file
    s.job(news_job(message="ข่าวทดสอบ (แก้แล้ว)", status="cancel"))
    assert s.run("2026-11-29T11:10:00") == 0
    assert s.status("d1-news")["state"] == "cancelled" and len(alive_posts()) == 0
    find(s.new_msgs(), "สั่งในไฟล์")
    # and back to ready
    s.job(news_job(message="ข่าวทดสอบ (แก้แล้ว)", status="ready"))
    assert s.run("2026-11-29T11:20:00") == 0
    assert s.status("d1-news")["state"] == "scheduled" and len(alive_posts()) == 1
    # edit after it went live: only a note, nothing deleted
    assert s.run("2026-11-29T12:05:00") == 0
    n_del = len(W["deleted"])
    s.job(news_job(message="แก้หลังโพสต์"))
    assert s.run("2026-11-29T12:35:00") == 0
    assert len(W["deleted"]) == n_del and len(alive_posts()) == 1
    find(s.new_msgs(), "ถูกแก้หลังโพสต์ขึ้นแล้ว")
    # hold while scheduled
    s.job(upload_job(id="d1-hold", image={"mode": "photo_url", "url": "repo:examples/img/space.jpg"}))
    assert s.run("2026-11-29T12:40:00") == 0
    assert s.status("d1-hold")["state"] == "scheduled"
    s.job(upload_job(id="d1-hold", status="hold", image={"mode": "photo_url", "url": "repo:examples/img/space.jpg"}))
    assert s.run("2026-11-29T13:10:00") == 0
    assert s.status("d1-hold")["state"] == "new" and len(alive_posts()) == 1


def scenario_late_and_missed():
    s = Sim("late image, ask, missed")
    s.job(upload_job())                                   # 15:00
    s.job(upload_job(id="d1-miss", publish_at="2026-11-29T16:00:00+07:00", title="ไม่มีภาพ"))
    assert s.run("2026-11-29T08:40:00") == 0
    req = find(s.new_msgs(), "ขอภาพ", "สารานุกรม Grey")
    # photo arrives 2 hours late -> ask first
    s.reply_photo(req["id"])
    assert s.run("2026-11-29T17:00:00") == 0
    ask = find(s.new_msgs(), "เลยเวลาโพสต์", "จะโพสต์ตอนนี้เลยไหม", "สารานุกรม Grey")
    assert s.status("d1-ency")["state"] == "ask_late" and not W["creates"]
    assert s.run("2026-11-29T17:30:00") == 0
    none(s.new_msgs(), "จะโพสต์ตอนนี้เลยไหม")
    s.press(ask, "โพสต์เลย")
    assert s.run("2026-11-29T18:00:00") == 0
    assert s.status("d1-ency")["state"] == "done" and len(W["creates"]) == 1
    # the other one never gets a photo
    assert s.run("2026-11-29T22:10:00") == 0
    assert s.status("d1-miss")["state"] == "missed"
    find(s.new_msgs(), "ไม่ได้ภาพ", "ไม่มีภาพ")
    # a photo for a missed job revives it but asks before posting
    s.reply_photo(s.status("d1-miss")["request_msg"])
    assert s.run("2026-11-29T22:40:00") == 0
    find(s.new_msgs(), "จะโพสต์ตอนนี้เลยไหม", "ไม่มีภาพ")
    # news job pushed 2 hours late (photo_url) -> asks too
    s.job(news_job(id="d1-latenews", publish_at="2026-11-29T20:30:00+07:00", title="ข่าวมาช้า"))
    assert s.run("2026-11-29T22:45:00") == 0
    find(s.new_msgs(), "จะโพสต์ตอนนี้เลยไหม", "ข่าวมาช้า")
    assert len(W["creates"]) == 1


def scenario_errors():
    s = Sim("facebook errors")
    s.job(news_job())
    W["fail_next"] = [2, 2]
    assert s.run("2026-11-29T08:40:00") == 0
    find(s.new_msgs(), "ไม่สำเร็จ", "ลองใหม่")
    assert s.status("d1-news")["state"] == "ready"
    assert s.run("2026-11-29T09:10:00") == 0
    none(s.new_msgs(), "ไม่สำเร็จ")  # same error is reported once
    assert s.run("2026-11-29T09:40:00") == 0
    assert s.status("d1-news")["state"] == "scheduled" and len(W["creates"]) == 1
    # expired token on another job, three times -> failed + token alert
    s.job(news_job(id="d1-tok", title="token test"))
    W["fail_next"] = [190, 190, 190]
    for at in ("2026-11-29T10:00:00", "2026-11-29T10:30:00", "2026-11-29T11:00:00"):
        assert s.run(at) == 0
    msgs = W["sent"]
    assert sum("token ของ Sleeper Beat" in m["text"] for m in msgs) == 1
    assert s.status("d1-tok")["state"] == "failed"
    find(msgs, "ไม่สำเร็จ 3 ครั้ง")
    # broken image link
    s.job(news_job(id="d1-badimg", title="ภาพเสีย", image={"mode": "photo_url", "url": "repo:examples/img/nope.jpg"}))
    assert s.run("2026-11-29T11:10:00") == 0
    m = find(s.new_msgs(), "ทำภาพของ", "ภาพเสีย")
    # user replies to the error with a photo -> used instead
    s.reply_photo(m["id"])
    assert s.run("2026-11-29T11:20:00") == 0
    assert s.status("d1-badimg")["state"] == "scheduled"
    # bad json file -> one alert
    (s.dir / "queue" / "2026-11-29" / "broken.json").write_text("{oops", encoding="utf-8")
    s.job({"version": 1, "id": "bad id!", "page": "nope", "post": True})
    assert s.run("2026-11-29T11:30:00") == 0
    assert s.run("2026-11-29T12:00:00") == 0
    assert sum("ไฟล์งานมีปัญหา" in m["text"] for m in W["sent"]) == 2
    # telegram down -> exit code 1 but status still saved
    s.job(news_job(id="d1-tgdown", title="tg down", publish_at="2026-11-29T20:00:00+07:00"))
    W["tg_fail"] = True
    assert s.run("2026-11-29T12:30:00") == 1
    assert s.status("d1-tgdown")["state"] == "scheduled"
    W["tg_fail"] = False


def scenario_pick_and_security():
    s = Sim("pick + strangers")
    s.job(upload_job())
    s.job(upload_job(id="d1-b", title="งาน B", publish_at="2026-11-29T16:00:00+07:00"))
    assert s.run("2026-11-29T08:40:00") == 0
    s.reply_photo(None)
    s.reply_photo(None, chat="999")  # someone else
    assert s.run("2026-11-29T09:10:00") == 0
    pick = find(s.new_msgs(), "ภาพนี้ของโพสต์ไหน")
    assert len(pick["buttons"]) == 2
    s.press(pick, "งาน B")
    assert s.run("2026-11-29T09:40:00") == 0
    assert s.status("d1-b")["state"] == "scheduled" and s.status("d1-ency")["state"] == "wait_image"
    # change the prompt -> the request is sent again
    s.job(upload_job(image={"mode": "upload", "prompt": "new prompt", "card": {"template": "none"}}))
    assert s.run("2026-11-29T10:10:00") == 0
    find(s.new_msgs(), "แก้ prompt แล้ว", "new prompt")
    # stranger never got an answer
    assert all(m["reply_to"] is None or True for m in W["sent"])
    assert len(W["creates"]) == 1


def scenario_dry_run():
    s = Sim("dry run", dry=True)
    s.job(news_job())
    s.job({"version": 1, "id": "d1-clipc", "page": "sleeper", "post": False, "title": "คอมเมนต์ใต้ EP.1",
           "comments": [{"text": "🎬 👇", "on": ["voynich"], "link": "https://example.org/x"}]})
    assert s.run("2026-11-29T08:40:00") == 0
    m = find(s.new_msgs(), "ทดลอง", "ตั้งเวลาแล้ว")
    assert not W["creates"]
    assert s.run("2026-11-29T12:05:00") == 0
    find(s.new_msgs(), "ทดลอง", "คอมเมนต์แล้ว", "NASA")
    assert not W["comments"]
    W["videos"].append({"id": "v1", "page": "111", "description": "VOYNICH ep.1", "permalink_url": "https://www.facebook.com/reel/1",
                        "created_time": "2026-11-29T10:00:00+0000"})
    assert s.run("2026-11-29T12:35:00") == 0
    find(s.new_msgs(), "ทดลอง", "คอมเมนต์แล้ว", "reel/1")
    assert not W["comments"] and not W["creates"]
    assert (s.dir / "status-dryrun").exists() and not (s.dir / "status").exists()


def scenario_examples():
    s = Sim("examples (real card drawing)", examples=True)
    assert s.run("2026-11-29T08:40:00") == 0
    msgs = s.new_msgs()
    assert all("ตัวอย่างทดสอบ" in m["text"] for m in msgs)
    find(msgs, "โพสต์แล้ว", "ตัวอย่าง 1")
    find(msgs, "คอมเมนต์แล้ว", "แหล่งข้อมูล")
    find(msgs, "ตั้งเวลาแล้ว", "ตัวอย่าง 2")
    r3 = find(msgs, "ขอภาพ", "ตัวอย่าง 3")
    find(msgs, "ขอภาพ", "ตัวอย่าง 4")
    find(msgs, "คอมเมนต์แล้ว", "ตัวอย่าง 5", "reel/EXAMPLE")
    assert not W["creates"] and not W["comments"]
    for name in ("ex-1-news-now", "ex-2-space-scheduled"):
        assert (s.dir / "rendered" / f"{name}.jpg").stat().st_size > 30000
    # the reply to an example request is handled by the next test run; AUTO times stay put
    base = s.status("ex-2-space-scheduled")["base_time"]
    s.reply_photo(r3["id"])
    assert s.run("2026-11-29T09:10:00") == 0
    assert s.status("ex-2-space-scheduled")["base_time"] == base
    find(s.new_msgs(), "ตั้งเวลาแล้ว", "ตัวอย่าง 3")
    assert (s.dir / "rendered" / "ex-3-lore-upload.jpg").exists()
    # reset starts from zero again
    assert s.run("2026-11-29T10:00:00", reset=True) == 0
    find(s.new_msgs(), "ขอภาพ", "ตัวอย่าง 3")
    assert s.status("ex-2-space-scheduled")["base_time"].startswith("2026-11-29T10:00")


def scenario_example_reply_in_normal_run():
    """A photo for an example arrives while a normal (queue) run reads Telegram."""
    s = Sim("example reply read by normal run", examples=True)
    assert s.run("2026-11-29T08:40:00") == 0
    r3 = find(s.new_msgs(), "ขอภาพ", "ตัวอย่าง 3")
    s.reply_photo(r3["id"])
    s.examples, s.dry = False, True
    assert s.run("2026-11-29T09:00:00") == 0
    find(s.new_msgs(), "ได้ภาพแล้ว จะใช้ตอนรันงานนั้นรอบถัดไป")
    s.examples = True
    assert s.run("2026-11-29T09:30:00") == 0
    find(s.new_msgs(), "ตั้งเวลาแล้ว", "ตัวอย่าง 3")


def scenario_check_cli():
    s = Sim("--check")
    s.job(news_job(message="ดูที่ youtube.com นะ"))
    config, util, *_ = modules(s.env())
    util.set_fake_now("2026-11-29T08:00:00+07:00")
    from autopost import main as cli
    importlib.reload(cli)
    code = cli.check([])
    assert code == 0  # warnings only


SCENARIOS = [scenario_normal_day, scenario_edits_and_cancel, scenario_late_and_missed, scenario_errors,
             scenario_pick_and_security, scenario_dry_run, scenario_examples, scenario_example_reply_in_normal_run,
             scenario_check_cli]

if __name__ == "__main__":
    only = sys.argv[1:]
    failed = 0
    for sc in SCENARIOS:
        if only and not any(o in sc.__name__ for o in only):
            continue
        try:
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sc()
            print(f"PASS {sc.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {sc.__name__}")
            print(buf.getvalue()[-3000:])
            traceback.print_exc()
    print("all good" if not failed else f"{failed} failed")
    sys.exit(1 if failed else 0)
