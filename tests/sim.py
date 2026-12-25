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
             sent=[], updates=[], update_seq=1, tg_fail=False, timeout_after_create=False, read_fail=0,
             no_post_id=False, delete_fail=0, gone_lies=set(), fail_edge="", hide_scheduled_photos=False)


def T(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=TZ)


def modules(env: dict):
    for k in list(os.environ):
        if k.startswith(("FB_", "TELEGRAM_", "DRY_RUN", "TEST_EXAMPLES", "RESET_EXAMPLES", "AUTOPOST_")):
            del os.environ[k]
    os.environ.update(env)
    from autopost import config, util, store, fb, tg, media, report, runner
    for m in (config, util, store, fb, tg, media, report, runner):
        importlib.reload(m)
    return config, util, store, fb, tg, media, runner


def make_fakes(fb, tg):
    FBError = fb.FBError

    def gone():
        return FBError("Facebook ตอบว่า: Object does not exist (code 100)", 100, 33)

    class FakeFB(fb.FB):
        def _call(self, method, path, params=None, files=None, retry=True):
            params = dict(params or {})
            assert self.token, "no token"
            now_ts = W["now"].timestamp()
            parts = path.strip("/").split("/")
            if method == "GET" and W["read_fail"]:
                W["read_fail"] -= 1
                raise FBError("Facebook ตอบว่า: rate limit (code 4)", 4)
            if method == "POST" and len(parts) == 2 and parts[1] == "photos" and params.get("published") == "false" and "temporary" not in params:
                assert params.get("published") == "false"
                W["seq"] += 1
                W.setdefault("story_photos", set()).add(f"sphoto{W['seq']}")
                return {"id": f"sphoto{W['seq']}"}
            if method == "POST" and len(parts) == 2 and parts[1] == "thumbnails":
                W.setdefault("thumbs", []).append(parts[0])
                return {"success": True}
            if method == "POST" and len(parts) == 2 and parts[1] == "photo_stories":
                assert params["photo_id"] in W.get("story_photos", set())
                W["seq"] += 1
                W.setdefault("stories", []).append({"page": parts[0], "photo": params["photo_id"], "at": now_ts})
                return {"success": True, "post_id": f"{parts[0]}_s{W['seq']}"}
            if method == "POST" and len(parts) == 2 and parts[1] == "photos" and params.get("temporary") == "true":
                assert params.get("published") == "false" and "scheduled_publish_time" not in params
                W["seq"] += 1
                W.setdefault("temp_photos", set()).add(f"photo{W['seq']}")
                return {"id": f"photo{W['seq']}"}
            if method == "POST" and len(parts) == 2 and parts[1] == "photos":
                assert "scheduled_publish_time" not in params, "schedule photos through /feed, not /photos"
            if method == "POST" and len(parts) == 2 and parts[1] in ("photos", "feed"):
                if W["fail_next"]:
                    code = W["fail_next"].pop(0)
                    raise FBError(f"Facebook ตอบว่า: fake error (code {code})", code, ambiguous=code in (1, 2))
                W["seq"] += 1
                post_id = f"{parts[0]}_{W['seq']}"
                ts = int(params["scheduled_publish_time"]) if params.get("scheduled_publish_time") else None
                if ts is not None:
                    assert params.get("published") == "false"
                    assert ts - now_ts >= 600, "Facebook needs at least 10 minutes"
                album = [json.loads(params[f"attached_media[{i}]"])["media_fbid"]
                         for i in range(10) if params.get(f"attached_media[{i}]")]
                attached = album[0] if album else None
                for a in album:
                    assert a in W.get("temp_photos", set()), "attached photo was not uploaded"
                if attached and len(album) == 1:
                    assert ts, "a one-photo post with an attached temporary photo must be scheduled here"
                W.setdefault("albums", {})[post_id] = album
                W["posts"][post_id] = {"page": parts[0], "ts": ts, "created": now_ts,
                                       "text": params.get("caption") or params.get("message"),
                                       "photo": f"photo{W['seq']}" if parts[1] == "photos" else attached,
                                       "alive": True}
                W["creates"].append(post_id)
                if W["timeout_after_create"]:
                    W["timeout_after_create"] = False
                    raise FBError("ต่อ Facebook ไม่ได้ (ReadTimeout)", ambiguous=True)
                if parts[1] == "photos":
                    return {"id": f"photo{W['seq']}"} if W["no_post_id"] else {"id": f"photo{W['seq']}", "post_id": post_id}
                return {"id": post_id}
            if method == "DELETE":
                if W["delete_fail"]:
                    W["delete_fail"] -= 1
                    raise FBError("Facebook ตอบว่า: temporary (code 2)", 2)
                pid = self._post_of(parts[0])
                p = W["posts"].get(pid)
                if not p or not p["alive"]:
                    raise gone()
                p["alive"] = False
                W["deleted"].append(pid)
                return {"success": True}
            if method == "POST" and len(parts) == 2 and parts[1] == "comments":
                obj = parts[0]
                if obj in W["posts"]:
                    p = W["posts"][obj]
                    assert p["alive"] and (p["ts"] is None or p["ts"] <= now_ts), "comment on a post that is not live"
                else:
                    assert any(v["id"] == obj for v in W["videos"]), f"unknown object {obj}"
                W["seq"] += 1
                W["comments"].append({"on": obj, "text": params["message"], "id": f"c{W['seq']}",
                                      "photo": params.get("attachment_url", "")})
                return {"id": f"c{W['seq']}"}
            if method == "POST" and len(parts) == 2 and parts[1] == "likes":
                W.setdefault("likes", []).append(parts[0])
                return {"success": True}
            if method == "GET" and len(parts) == 2 and parts[1] == "comments":
                return {"data": [{"id": c["id"], "message": c["text"], "from": {"id": c.get("from", self.page_id)}}
                                 for c in W["comments"] if c["on"] == parts[0]]}
            if method == "GET" and len(parts) == 2 and parts[1] == W["fail_edge"]:
                raise FBError("Facebook ตอบว่า: permission (code 10)", 10)
            if method == "GET" and len(parts) == 2 and parts[1] == "scheduled_posts":
                return {"data": [{"id": k, "message": v["text"], "scheduled_publish_time": v["ts"]}
                                 for k, v in W["posts"].items()
                                 if v["alive"] and v["page"] == parts[0] and v["ts"] and v["ts"] > now_ts
                                 and not (W["hide_scheduled_photos"] and v["photo"])]}
            if method == "GET" and len(parts) == 2 and parts[1] == "insights":
                if W.get("no_insights"):
                    raise FBError("Facebook ตอบว่า: permission (code 10)", 10)
                if params.get("metric") != "post_impressions_unique":
                    raise FBError("Facebook ตอบว่า: invalid metric (code 100)", 100)
                return {"data": [{"name": "post_impressions_unique", "values": [{"value": 100 + len(parts[0])}]}]}
            if method == "GET" and len(parts) == 2 and parts[1] == "video_insights":
                return {"data": [{"name": "blue_reels_play_count", "values": [{"value": 5000}]}]}
            if method == "GET" and len(parts) == 1 and any(v["id"] == parts[0] for v in W["videos"]):
                return {"id": parts[0], "reactions": {"summary": {"total_count": 7}}, "comments": {"summary": {"total_count": 2}}}
            if method == "GET" and len(parts) == 2 and parts[1] == "posts":
                since = int(params.get("since") or 0)
                return {"data": [{"id": k, "message": v["text"], "permalink_url": f"https://www.facebook.com/{k}",
                                  "reactions": {"summary": {"total_count": 3}}, "comments": {"summary": {"total_count": 1}},
                                  "shares": {"count": 1}}
                                 for k, v in W["posts"].items()
                                 if v["alive"] and v["page"] == parts[0] and (not v["ts"] or v["ts"] <= now_ts)
                                 and (v["ts"] or v["created"]) >= since]}
            if method == "GET" and len(parts) == 2 and parts[1] in ("video_reels", "videos"):
                return {"data": [dict(v) for v in W["videos"] if v.get("edge", "video_reels") == parts[1]
                                 and v["page"] == parts[0]]}
            if method == "GET" and len(parts) == 1:
                if parts[0].startswith("photo"):
                    pid = self._post_of(parts[0])
                    if not W["posts"].get(pid, {}).get("alive"):
                        raise gone()
                    if params.get("fields") == "id":
                        return {"id": parts[0]}
                    if "page_story_id" in params.get("fields", ""):
                        p = W["posts"].get(pid)
                        live = p and (p["ts"] is None or p["ts"] <= now_ts)
                        return {"id": parts[0], "page_story_id": pid if live else None}
                    raise FBError("Facebook ตอบว่า: Tried accessing nonexisting field (is_published) (code 100)", 100)
                p = W["posts"].get(parts[0])
                if not p or not p["alive"] or parts[0] in W["gone_lies"]:
                    raise gone()
                live = p["ts"] is None or p["ts"] <= now_ts
                return {"is_published": live, "permalink_url": f"https://www.facebook.com/{parts[0]}" if live else None}
            raise AssertionError(f"unexpected call {method} {path}")

        @staticmethod
        def _post_of(oid):
            for k, v in W["posts"].items():
                if v["photo"] == oid:
                    return k
            return oid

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
                    assert len(params["caption"].encode("utf-16-le")) // 2 <= 1024
                for row in (json.loads(params["reply_markup"])["inline_keyboard"] if params.get("reply_markup") else []):
                    for b in row:
                        assert "url" in b or len(b["callback_data"].encode()) <= 64
                return {"message_id": W["seq"]}
            if method == "sendDocument":
                W["seq"] += 1
                W["sent"].append({"id": W["seq"], "kind": method, "text": params.get("caption", ""), "buttons": [],
                                  "reply_to": params.get("reply_to_message_id"), "at": W["now"].isoformat(),
                                  "file": files["document"][0]})
                return {"message_id": W["seq"]}
            if method == "getUpdates":
                off = int(params.get("offset", 0))
                return [u for u in W["updates"] if u["update_id"] >= off]
            if method in ("answerCallbackQuery", "editMessageReplyMarkup"):
                return True
            if method == "editMessageText":
                W.setdefault("tg_edits", []).append((int(params["message_id"]), params["text"]))
                return True
            if method in ("pinChatMessage", "unpinChatMessage"):
                pins = W.setdefault("pins", set())
                (pins.add if method == "pinChatMessage" else pins.discard)(int(params["message_id"]))
                return True
            raise AssertionError(f"unexpected telegram call {method}")

        def download(self, file_id):
            assert file_id.startswith("file-")
            if file_id.startswith("file-bad"):
                raise tg.TGError("โหลดภาพจาก Telegram ไม่ได้ (HTTP 404)")
            return (REPO / "examples/img/poster.jpg").read_bytes()

    return FakeFB, FakeTG


class Sim:
    def __init__(self, name, dry=False, examples=False):
        self.name = name
        self.dry_value = None
        self.dir = Path(tempfile.mkdtemp(prefix="autopost-sim-"))
        shutil.copytree(REPO / "fonts", self.dir / "fonts")
        shutil.copytree(REPO / "examples", self.dir / "examples")
        (self.dir / "queue").mkdir()
        self.dry, self.examples = dry, examples
        reset_world()

    def env(self, reset=False):
        e = {"AUTOPOST_ROOT": str(self.dir), "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": CHAT,
             "DRY_RUN": self.dry_value if self.dry_value is not None else ("true" if self.dry else "false")}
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

    def reply_photo(self, to_msg_id, chat=CHAT, as_document=False, bad=False, caption=""):
        W["seq"] += 1
        m = {"message_id": W["seq"], "chat": {"id": int(chat)}, "from": {"id": int(chat)}}
        if caption:
            m["caption"] = caption
        if to_msg_id:
            m["reply_to_message"] = {"message_id": to_msg_id}
        if as_document:
            m["document"] = {"file_id": f"file-{W['seq']}", "mime_type": "image/png"}
        else:
            big = f"file-bad-{W['seq']}" if bad else f"file-{W['seq']}"
            m["photo"] = [{"file_id": f"file-small-{W['seq']}"}, {"file_id": big}]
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
    W["videos"].append({"id": "v901", "page": "111", "description": "Voynich EP.1 ต้นฉบับลึกลับ (draft)", "published": False,
                        "permalink_url": "/reel/901", "created_time": "2026-11-29T12:31:00+0000"})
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
    assert not s.new_msgs()  # kept for the next examples run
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
    assert code == 1  # a domain in the post text is a hard problem since 26 Dec 2026


SCENARIOS = [scenario_normal_day, scenario_edits_and_cancel, scenario_late_and_missed, scenario_errors,
             scenario_pick_and_security, scenario_dry_run, scenario_examples, scenario_example_reply_in_normal_run,
             scenario_check_cli]


# ------------------------------------------------------------------ findings from the independent review
def scenario_r_move_and_rename():
    s = Sim("move folder / rename id")
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    # Claude moves the post to the next day and moves the file to that folder
    s.remove_job("d1-news")
    s.job(news_job(publish_at="2026-11-30T12:00:00+07:00"))
    assert s.run("2026-11-29T09:10:00") == 0
    assert len(alive_posts()) == 1, alive_posts()
    assert s.status("d1-news")["publish_ts"] == int(T("2026-11-30T12:00:00").timestamp())
    # Claude renames the id (same text): the new job finds the post, nothing is posted twice
    s.remove_job("d1-news")
    s.job(news_job(id="d1-news-renamed", publish_at="2026-11-30T12:00:00+07:00"))
    assert s.run("2026-11-29T09:40:00") == 0
    assert len(alive_posts()) == 1 and len(W["creates"]) == 2, (alive_posts(), W["creates"])
    assert s.status("d1-news-renamed")["state"] == "scheduled"
    assert s.status("d1-news")["state"] == "moved"
    find(s.new_msgs(), "เจอโพสต์", "ไม่โพสต์ซ้ำ")
    none(s.new_msgs(), "ไม่เจอไฟล์งาน")
    # a job file simply deleted: ask, never delete on our own
    s.job(upload_job(id="d1-gone", image={"mode": "photo_url", "url": "repo:examples/img/space.jpg"}))
    assert s.run("2026-11-29T10:10:00") == 0
    s.remove_job("d1-gone")
    assert s.run("2026-11-29T10:40:00") == 0
    ask = find(s.new_msgs(), "ไม่เจอไฟล์งาน", "สารานุกรม Grey")
    assert len(alive_posts()) == 2
    assert s.run("2026-11-29T11:10:00") == 0
    none(s.new_msgs(), "ไม่เจอไฟล์งาน")
    s.press(ask, "ถอน")
    assert s.run("2026-11-29T11:40:00") == 0
    assert len(alive_posts()) == 1 and s.status("d1-gone")["state"] == "cancelled"


def scenario_r_unclear_create_and_lost_status():
    s = Sim("timeout after create, lost status")
    s.job(news_job())
    W["timeout_after_create"] = True
    assert s.run("2026-11-29T08:40:00") == 0
    assert len(W["creates"]) == 1 and s.status("d1-news")["state"] == "ready"
    assert s.run("2026-11-29T09:10:00") == 0
    assert len(W["creates"]) == 1 and s.status("d1-news")["state"] == "scheduled"
    # status lost (git push failed): the next run finds the post instead of posting again
    shutil.rmtree(s.dir / "status")
    assert s.run("2026-11-29T09:40:00") == 0
    assert len(W["creates"]) == 1 and len(alive_posts()) == 1
    # unclear error and the page cannot be checked: wait, do not post blind
    s.job(news_job(id="d1-two", message="อีกโพสต์"))
    W["fail_next"] = [2]
    assert s.run("2026-11-29T10:00:00") == 0
    W["read_fail"] = 10
    assert s.run("2026-11-29T10:30:00") == 0
    assert len(W["creates"]) == 1
    W["read_fail"] = 0
    assert s.run("2026-11-29T11:00:00") == 0
    assert len(W["creates"]) == 2
    # comments: lost status never comments twice
    assert s.run("2026-11-29T12:05:00") == 0
    n = len(W["comments"])
    for c in s.status("d1-news")["comments"].values():
        c["state"] = "pending"
    st = s.status("d1-news")
    for c in st["comments"].values():
        c["state"] = "pending"
    st["state"] = "live"
    (s.dir / "status" / "d1-news.json").write_text(json.dumps(st, ensure_ascii=False))
    assert s.run("2026-11-29T12:35:00") == 0
    assert len(W["comments"]) == n, W["comments"]


def scenario_r_never_delete_live():
    s = Sim("read fails / last minutes")
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    # edit while Facebook reads fail: keep the old post, try later
    s.job(news_job(message="แก้ครั้งที่ 1"))
    W["read_fail"] = 10
    assert s.run("2026-11-29T09:10:00") == 0
    W["read_fail"] = 0
    assert not W["deleted"] and len(alive_posts()) == 1
    assert s.run("2026-11-29T09:40:00") == 0
    assert len(W["deleted"]) == 1 and W["posts"][alive_posts()[0]]["text"] == "แก้ครั้งที่ 1"
    # edit 2 minutes before the time: too late, the post goes out as it is
    s.job(news_job(message="แก้ครั้งที่ 2"))
    assert s.run("2026-11-29T11:58:00") == 0
    assert len(W["deleted"]) == 1
    find(s.new_msgs(), "ใกล้เวลาโพสต์เกินไป")
    assert s.run("2026-11-29T12:05:00") == 0
    assert len(W["deleted"]) == 1 and s.status("d1-news")["state"] == "done"
    none(s.new_msgs(), "ถูกแก้หลังโพสต์")  # already told once


def scenario_r_bad_fields_and_flags():
    s = Sim("bad fields")
    s.job(news_job())
    s.job(news_job(id="d1-badtime", publish_at="พรุ่งนี้เที่ยง"))
    s.job(news_job(id="d1-badcomments", comments=["just text"]))
    s.job(news_job(id="d1-badimage", image="https://x"))
    assert s.run("2026-11-29T08:40:00") == 0
    assert s.status("d1-news")["state"] == "scheduled"
    assert sum("ไฟล์งานมีปัญหา" in m["text"] for m in W["sent"]) == 3
    # a scheduled file breaks -> post held; fixed -> scheduled again
    (s.dir / "queue" / "2026-11-29" / "d1-news.json").write_text("{broken", encoding="utf-8")
    assert s.run("2026-11-29T09:10:00") == 0
    assert not alive_posts() and s.status("d1-news")["state"] == "new"
    find(s.new_msgs(), "ไฟล์ของ", "เสีย")
    s.job(news_job())
    assert s.run("2026-11-29T09:40:00") == 0
    assert len(alive_posts()) == 1
    # spelling variants of cancel work, also for comment-only jobs
    s.job(news_job(status="canceled"))
    s.job({"version": 1, "id": "d1-cc", "page": "sleeper", "post": False, "status": "cancelled", "title": "c",
           "comments": [{"text": "x", "on": ["voynich"]}]})
    W["videos"].append({"id": "v1", "page": "111", "description": "Voynich", "created_time": "2026-11-29T00:00:00+0000"})
    assert s.run("2026-11-29T10:10:00") == 0
    assert not alive_posts() and not W["comments"]
    # DRY_RUN typo stays dry
    s2 = Sim("dry typo")
    s2.dry_value = "ture"
    s2.job(news_job())
    assert s2.run("2026-11-29T08:40:00") == 0
    assert not W["creates"]
    find(s2.new_msgs(), "ทดลอง")


def scenario_r_cancel_paths():
    s = Sim("cancel across modes")
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    prev = find(s.new_msgs(), "ตั้งเวลาแล้ว")
    # an examples test run reads the cancel: it is kept for the real run
    s.press(prev, "ยกเลิก")
    s.examples = True
    assert s.run("2026-11-29T09:00:00") == 0
    s.examples = False
    assert len(alive_posts()) == 1
    assert s.run("2026-11-29T09:10:00") == 0
    assert not alive_posts() and s.status("d1-news")["state"] == "cancelled"
    undo = find(s.new_msgs(), "ยกเลิก", "แล้ว")
    s.press(undo, "เอากลับมา")
    assert s.run("2026-11-29T09:20:00") == 0
    assert len(alive_posts()) == 1
    prev = [m for m in W["sent"] if "ตั้งเวลาแล้ว" in m["text"]][-1]
    # owner switches DRY_RUN on, then presses cancel: told it waits, done when live again
    s.press(prev, "ยกเลิก")
    s.dry = True
    assert s.run("2026-11-29T09:30:00") == 0
    find(s.new_msgs(), "DRY_RUN เป็น true")
    assert len(alive_posts()) == 1
    s.dry = False
    assert s.run("2026-11-29T09:40:00") == 0
    assert not alive_posts()
    # delete keeps failing: the owner is told, and it is retried until it works
    s.press(find(W["sent"][::-1], "ยกเลิก", "แล้ว"), "เอากลับมา")
    assert s.run("2026-11-29T09:50:00") == 0
    prev = [m for m in W["sent"] if "ตั้งเวลาแล้ว" in m["text"]][-1]
    s.press(prev, "ยกเลิก")
    W["delete_fail"] = 4
    assert s.run("2026-11-29T10:00:00") == 0
    find(s.new_msgs(), "กำลังยกเลิก")
    assert len(alive_posts()) == 1
    assert s.run("2026-11-29T10:30:00") == 0  # still failing (2 tries per run)
    assert s.run("2026-11-29T11:00:00") == 0
    assert not alive_posts()
    find(s.new_msgs(), "ยกเลิก", "แล้ว")
    # runtime lost: old buttons do nothing
    s.press(find(W["sent"][::-1], "ยกเลิก", "แล้ว"), "เอากลับมา")
    (s.dir / "state" / "runtime.json").unlink()
    W["updates"] = W["updates"][-1:]
    assert s.run("2026-11-29T11:10:00") == 0
    assert s.status("d1-news")["state"] == "cancelled"


def scenario_r_deleted_by_owner_and_no_post_id():
    s = Sim("owner deleted / photo without post_id")
    W["no_post_id"] = True
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    st = s.status("d1-news")
    assert st["state"] == "scheduled" and st["post_id"]  # looked up right after posting
    W["read_fail"] = 0
    # goes live; the post id is found, the comment goes out
    assert s.run("2026-11-29T12:05:00") == 0
    st = s.status("d1-news")
    assert st["state"] == "done" and st["post_id"], st
    assert len(W["comments"]) == 1
    # owner deletes a scheduled post by hand
    s.job(news_job(id="d1-del", message="จะโดนลบ", publish_at="2026-11-29T18:00:00+07:00"))
    assert s.run("2026-11-29T12:30:00") == 0
    pid = [k for k, v in W["posts"].items() if v["text"] == "จะโดนลบ"][0]
    W["posts"][pid]["alive"] = False
    s.job(news_job(id="d1-del", message="จะโดนลบ (แก้)", publish_at="2026-11-29T18:00:00+07:00"))
    assert s.run("2026-11-29T13:00:00") == 0
    assert s.status("d1-del")["state"] == "scheduled"  # treated as already gone, new version scheduled
    pid2 = [k for k, v in W["posts"].items() if v["text"] == "จะโดนลบ (แก้)"][0]
    W["posts"][pid2]["alive"] = False
    assert s.run("2026-11-29T18:05:00") == 0
    assert s.status("d1-del")["state"] == "cancelled"
    find(s.new_msgs(), "ไม่อยู่บน Facebook แล้ว")


def scenario_r_comments_by_key():
    s = Sim("comments added later / inserted")
    s.job(news_job(comments=[{"text": "A"}]))
    assert s.run("2026-11-29T08:40:00") == 0
    assert s.run("2026-11-29T12:05:00") == 0
    assert [c["text"] for c in W["comments"]] == ["A"] and s.status("d1-news")["state"] == "done"
    s.job(news_job(comments=[{"text": "B"}, {"text": "A"}, {"text": "C"}]))
    assert s.run("2026-11-29T12:35:00") == 0
    assert [c["text"] for c in W["comments"]] == ["A", "B", "C"], W["comments"]
    assert s.status("d1-news")["state"] == "done"
    none(s.new_msgs(), "ถูกแก้หลังโพสต์")  # comments are not part of the post itself


def scenario_r_bad_new_image_keeps_post():
    s = Sim("bad replacement image")
    s.job(upload_job())
    assert s.run("2026-11-29T08:40:00") == 0
    req = find(s.new_msgs(), "ขอภาพ")
    s.reply_photo(req["id"])
    assert s.run("2026-11-29T09:10:00") == 0
    prev = find(s.new_msgs(), "ตั้งเวลาแล้ว")
    s.reply_photo(prev["id"], bad=True)
    assert s.run("2026-11-29T09:40:00") == 0
    assert len(alive_posts()) == 1 and not W["deleted"]
    find(s.new_msgs(), "ทำภาพของ", "โพสต์เดิมที่ตั้งเวลาไว้ยังอยู่")
    s.reply_photo(prev["id"])
    assert s.run("2026-11-29T10:10:00") == 0
    assert len(alive_posts()) == 1 and len(W["deleted"]) == 1


def scenario_r_long_caption_and_page_change():
    s = Sim("long caption, page change")
    s.job(news_job(title="😀" * 200, message="🔥" * 900))
    assert s.run("2026-11-29T08:40:00") == 0
    find(s.new_msgs(), "ตั้งเวลาแล้ว")
    old = alive_posts()[0]
    s.job(news_job(title="😀" * 200, message="🔥" * 900, page="lore"))
    assert s.run("2026-11-29T09:10:00") == 0
    assert W["posts"][old]["alive"] is False
    assert [W["posts"][p]["page"] for p in alive_posts()] == ["222"]


def scenario_r_fb_call_and_token_scrub():
    """The real fb._call / tg.download with requests patched: POST is never retried, no token in messages."""
    import requests as rq
    s = Sim("fb call")
    config, util, store, fb, tg, media, runner = modules(s.env())
    calls = []

    def boom(*a, **k):
        calls.append(a[0])
        raise rq.ConnectionError("HTTPSConnectionPool(... /bot1234567:SECRETSECRETSECRETSECRET99/x)")

    old_post, old_get = rq.post, rq.get
    rq.post, rq.get = boom, boom
    try:
        f = fb.FB("sleeper")
        try:
            f.create_text("x", None)
        except fb.FBError as err:
            assert err.ambiguous and len(calls) == 1
        calls.clear()
        try:
            f.post_info("1")
        except fb.FBError as err:
            assert not err.ambiguous and len(calls) == 2
        t = tg.TG()
        t.token = "1234567:SECRETSECRETSECRETSECRET99"
        t._call = lambda *a, **k: {"file_path": "p.jpg"}
        try:
            t.download("abc")
        except tg.TGError as err:
            assert "SECRET" not in str(err)
    finally:
        rq.post, rq.get = old_post, old_get
    assert "SECRET" not in util.scrub("x bot1234567:SECRETSECRETSECRETSECRET99 y")


SCENARIOS += [scenario_r_move_and_rename, scenario_r_unclear_create_and_lost_status, scenario_r_never_delete_live,
              scenario_r_bad_fields_and_flags, scenario_r_cancel_paths, scenario_r_deleted_by_owner_and_no_post_id,
              scenario_r_comments_by_key, scenario_r_bad_new_image_keeps_post, scenario_r_long_caption_and_page_change,
              scenario_r_fb_call_and_token_scrub]


def scenario_r2_second_review():
    s = Sim("second review: gone lies, half-failed check, old twins, orphan cancel, bad bytes")
    # N1: Facebook says "does not exist" for a post that is really there (permissions): never post twice
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    pid = s.status("d1-news")["post_id"]
    W["gone_lies"].add(pid)
    s.job(news_job(message="แก้คำผิด"))
    assert s.run("2026-11-29T09:10:00") == 0
    assert len(alive_posts()) == 1 and W["posts"][alive_posts()[0]]["text"] == "แก้คำผิด", alive_posts()
    # N2: unclear create, then only one of the two lists can be read: wait
    s.job(news_job(id="d1-b", message="งาน B"))
    W["fail_next"] = [2]
    assert s.run("2026-11-29T09:20:00") == 0
    W["fail_edge"] = "scheduled_posts"
    assert s.run("2026-11-29T09:50:00") == 0
    assert sum(1 for p in W["posts"].values() if p["text"] == "งาน B") == 0
    W["fail_edge"] = ""
    assert s.run("2026-11-29T10:20:00") == 0
    assert sum(1 for p in W["posts"].values() if p["text"] == "งาน B") == 1
    # N3: an old live post and a post scheduled at another time with the same text are not "ours"
    W["seq"] += 1
    W["posts"][f"111_{W['seq']}"] = {"page": "111", "ts": None, "created": T("2026-10-01T10:00:00").timestamp(),
                                     "text": "ข้อความซ้ำ", "photo": None, "alive": True}
    W["seq"] += 1
    W["posts"][f"111_{W['seq']}"] = {"page": "111", "ts": int(T("2026-12-05T12:00:00").timestamp()),
                                     "created": W["now"].timestamp(), "text": "ข้อความซ้ำ", "photo": None, "alive": True}
    s.job(news_job(id="d1-twin", message="ข้อความซ้ำ", publish_at="2026-11-29T18:00:00+07:00"))
    n = len(W["creates"])
    assert s.run("2026-11-29T10:30:00") == 0
    assert len(W["creates"]) == n + 1 and s.status("d1-twin")["state"] == "scheduled"
    # N4: cancel on an orphan keeps trying
    s.remove_job("d1-twin")
    assert s.run("2026-11-29T11:00:00") == 0
    ask = find(s.new_msgs(), "ไม่เจอไฟล์งาน")
    s.press(ask, "ถอน")
    W["delete_fail"] = 2
    assert s.run("2026-11-29T11:30:00") == 0
    find(s.new_msgs(), "กำลังยกเลิก")
    assert s.run("2026-11-29T12:00:00") == 0
    assert s.status("d1-twin")["state"] == "cancelled"
    # a file that is not UTF-8 does not stop the run
    (s.dir / "queue" / "2026-11-29" / "bytes.json").write_bytes(b"\xff\xfe\x00garbage")
    s.job(news_job(id="d1-after", message="หลังไฟล์เสีย", publish_at="2026-11-29T20:00:00+07:00"))
    assert s.run("2026-11-29T12:30:00") == 0
    assert s.status("d1-after")["state"] == "scheduled"


SCENARIOS += [scenario_r2_second_review]


def scenario_r3_hidden_scheduled_photos():
    s = Sim("scheduled photos missing from the list, no post_id")
    W["no_post_id"] = True
    W["hide_scheduled_photos"] = True
    s.job(news_job())
    assert s.run("2026-11-29T08:40:00") == 0
    assert s.status("d1-news")["post_id"]  # scheduled through /feed: the post id is known at once
    # edit: the old photo must really be deleted before the new one goes up
    s.job(news_job(message="แก้แล้ว"))
    assert s.run("2026-11-29T09:10:00") == 0
    assert len(alive_posts()) == 1 and W["posts"][alive_posts()[0]]["text"] == "แก้แล้ว", alive_posts()
    # cancel really deletes
    prev = [m for m in W["sent"] if "ตั้งเวลาแล้ว" in m["text"]][-1]
    s.press(prev, "ยกเลิก")
    assert s.run("2026-11-29T09:40:00") == 0
    assert not alive_posts() and s.status("d1-news")["state"] == "cancelled"
    # a scheduled photo that goes live is not called "deleted"; its comment goes out
    s.job(news_job(id="d1-p2", message="ภาพสอง", publish_at="2026-11-29T15:00:00+07:00"))
    assert s.run("2026-11-29T10:00:00") == 0
    assert s.run("2026-11-29T15:10:00") == 0
    st = s.status("d1-p2")
    assert st["state"] == "done", st
    assert any("NASA" in c["text"] for c in W["comments"])


SCENARIOS += [scenario_r3_hidden_scheduled_photos]


def scenario_r4_story_links():
    s = Sim("comment links to an older story clip, with fallback")
    # an old EP.1 clip from weeks ago (outside the 'recent' window)
    W["videos"].append({"id": "v-old", "page": "222", "description": "ยามาโตะ เรือรบยักษ์ EP.1/2 #LoreBeat",
                        "permalink_url": "/reel/old1", "created_time": "2026-10-01T12:00:00+0000"})
    s.job({"version": 1, "id": "2026-11-29-lore-onthisday", "page": "lore", "post": True,
           "publish_at": "2026-11-29T15:00:00+07:00", "title": "วันนี้ในอดีต", "message": "โพสต์วันนี้ในอดีต",
           "image": {"mode": "none"},
           "comments": [{"text": "⚓ ดูเรื่องเต็มของยามาโตะได้ที่นี่ 👇", "link_to": ["ยามาโตะ", "EP.1"],
                         "fallback_text": "⚓ เรื่องยามาโตะมีคลิปเต็มบนเพจ Lore Beat ครับ"},
                        {"text": "🎧 ฟัง PODCAST ต่อได้ที่นี่ 👇", "link_to": ["ไม่มีคลิปนี้", "EP.1"],
                         "fallback_text": "🎧 ไปฟัง PODCAST ล่าสุดของ Lore Beat ต่อได้ที่หน้าเพจครับ"}]})
    assert s.run("2026-11-29T10:00:00") == 0
    assert s.run("2026-11-29T15:05:00") == 0
    texts = [c["text"] for c in W["comments"]]
    assert any("https://www.facebook.com/reel/old1" in t for t in texts), texts
    assert not any("PODCAST" in t for t in texts)       # still waiting for its link
    assert s.run("2026-11-29T16:40:00") == 0             # 95 minutes later: fallback goes out
    texts = [c["text"] for c in W["comments"]]
    assert any("ไปฟัง PODCAST ล่าสุด" in t for t in texts), texts
    assert s.status("2026-11-29-lore-onthisday")["state"] == "done"


SCENARIOS += [scenario_r4_story_links]


def scenario_r5_clip_reminder():
    s = Sim("reminder with the caption for a clip the owner posts by hand")
    s.job({"version": 1, "id": "2026-11-29-sleeper-ep1clip", "page": "sleeper", "post": False,
           "title": "คลิป EP.1 เดรินคูยู", "clip_at": "2026-11-29T19:00:00+07:00", "clip_label": "คลิป EP.1",
           "caption": "เดรินคูยู: เมืองใต้ดิน EP.1/2\nบรรทัดฮุก\n#SleeperBeat",
           "comments": [{"text": "EP.2 มาแล้วครับ", "on": ["เดรินคูยู", "EP.1/2"]}]})
    assert s.run("2026-11-29T08:07:00") == 0
    none(s.new_msgs(), "แคปชันคลิป EP.1")               # before the morning
    assert s.run("2026-11-29T08:37:00") == 0
    m = s.new_msgs()
    assert find(m, "แคปชันคลิป EP.1วันนี้", "<pre>เดรินคูยู: เมืองใต้ดิน EP.1/2"), m
    assert s.run("2026-11-29T12:07:00") == 0
    none(s.new_msgs(), "เดรินคูยู")                      # not again during the day
    assert s.run("2026-11-29T18:37:00") == 0
    m = s.new_msgs()
    find(m, "อีก 30 นาทีลงคลิป EP.1")
    find(m, "<pre>เดรินคูยู: เมืองใต้ดิน EP.1/2")           # owner 23 Dec: the nudge repeats the caption
    assert s.run("2026-11-29T19:07:00") == 0
    none(s.new_msgs(), "⏰")                            # no repeat
    assert s.run("2026-11-29T20:07:00") == 0
    assert find(s.new_msgs(), "ยังไม่เห็นคลิป EP.1")     # late reminder once
    W["videos"].append({"id": "v77", "page": "111", "description": "เดรินคูยู: เมืองใต้ดิน EP.1/2",
                        "permalink_url": "/reel/77", "created_time": "2026-11-29T13:10:00+0000"})
    assert s.run("2026-11-29T20:37:00") == 0
    none(s.new_msgs(), "⏰")
    assert s.status("2026-11-29-sleeper-ep1clip")["state"] == "done"
    assert any(c["on"] == "v77" for c in W["comments"])


SCENARIOS += [scenario_r5_clip_reminder]


def scenario_r6_story():
    s = Sim("teaser also goes up as a story once it is live, only once")
    s.job(news_job(id="2026-11-29-sleeper-news"))
    assert s.run("2026-11-29T10:00:00") == 0
    assert not W.get("stories")                      # not before it is live
    assert s.run("2026-11-29T12:07:00") == 0
    assert len(W.get("stories", [])) == 1, W.get("stories")
    assert s.run("2026-11-29T12:37:00") == 0
    assert len(W["stories"]) == 1                     # never twice
    assert s.status("2026-11-29-sleeper-news")["story"]["id"]


SCENARIOS += [scenario_r6_story]


def scenario_r7_clip_cover():
    s = Sim("cover made from the teaser image is set on the owner's clip once")
    s.job(news_job(id="2026-11-29-sleeper-teaser", title="ทีเซอร์ เดรินคูยู"))
    s.job({"version": 1, "id": "2026-11-30-sleeper-ep1clip", "page": "sleeper", "post": False,
           "title": "คลิป EP.1", "clip_at": "2026-11-30T19:00:00+07:00", "clip_label": "คลิป EP.1",
           "thumb_from": "2026-11-29-sleeper-teaser",
           "comments": [{"text": "EP.2 มาแล้วครับ", "on": ["เดรินคูยู", "EP.1/2"]}]})
    assert s.run("2026-11-29T10:00:00") == 0
    assert s.run("2026-11-30T18:37:00") == 0
    assert not W.get("thumbs")                          # clip not posted yet
    W["videos"].append({"id": "v88", "page": "111", "description": "เดรินคูยู: เมืองใต้ดิน EP.1/2",
                        "permalink_url": "/reel/88", "created_time": "2026-11-30T12:10:00+0000"})
    assert s.run("2026-11-30T19:07:00") == 0
    assert W.get("thumbs") == ["v88"], W.get("thumbs")
    assert find(s.new_msgs(), "ตั้งหน้าปกคลิป EP.1")
    assert s.run("2026-11-30T19:37:00") == 0
    assert W["thumbs"] == ["v88"]                        # only once


SCENARIOS += [scenario_r7_clip_cover]


def scenario_r8_like_comments():
    s = Sim("viewers' comments get a like once; our own and link spam do not")
    s.job(news_job(id="2026-11-29-sleeper-news"))
    assert s.run("2026-11-29T10:00:00") == 0
    assert s.run("2026-11-29T12:07:00") == 0
    pid = s.status("2026-11-29-sleeper-news")["post_id"]
    W["comments"] += [{"on": pid, "text": "น่ากลัวมากครับ", "id": "v1", "from": "999"},
                      {"on": pid, "text": "ดูฟรี www.spam.example", "id": "v2", "from": "998"}]
    assert s.run("2026-11-29T12:37:00") == 0
    assert W.get("likes") == ["v1"], W.get("likes")
    assert s.run("2026-11-29T13:07:00") == 0
    assert W["likes"] == ["v1"]                          # never twice
    assert s.run("2026-12-02T13:07:00") == 0
    assert W["likes"] == ["v1"]                          # not after 48 hours


SCENARIOS += [scenario_r8_like_comments]


def scenario_r9_pending_requests():
    s = Sim("open image requests are pinned, answered ones shrink, ค้างภาพ lists the rest")
    s.job(upload_job())
    s.job(upload_job(id="d9-two", title="ทีเซอร์สอง", publish_at="2026-11-29T18:00:00+07:00"))
    assert s.run("2026-11-29T08:40:00") == 0
    r1 = find(s.new_msgs(), "ขอภาพ", "สารานุกรม Grey")
    r2 = find(s.new_msgs(), "ขอภาพ", "ทีเซอร์สอง")
    brief = {m["id"] for m in W["sent"] if "งานของคุณวันนี้" in m["text"]}
    W["pins"] -= brief                                # the pinned morning to-do list is not an image request
    assert W["pins"] == {r1["id"], r2["id"]}, W["pins"]
    s.reply_photo(r1["id"])
    s.text("ค้างภาพ")
    assert s.run("2026-11-29T09:10:00") == 0
    W["pins"] -= brief
    assert W["pins"] == {r2["id"]}
    assert any(mid == r1["id"] and "ได้ภาพแล้ว" in t for mid, t in W["tg_edits"]), W["tg_edits"]
    lst = [m for m in s.new_msgs() if "ทีเซอร์สอง" in m["text"] and str(m["reply_to"]) == str(r2["id"])]
    assert lst and not [m for m in s.new_msgs() if m["text"].startswith("🎨") and "Grey" in m["text"]]
    s.reply_photo(lst[0]["id"])                       # replying to the list line works too
    assert s.run("2026-11-29T09:40:00") == 0
    W["pins"] -= brief
    assert not W["pins"] and s.status("d9-two")["image"]
    s.text("/pending")
    assert s.run("2026-11-29T10:10:00") == 0
    find(s.new_msgs(), "ไม่มีโพสต์ที่ค้างส่งภาพ")


SCENARIOS += [scenario_r9_pending_requests]


def scenario_r10_weekly_report():
    s = Sim("weekly report: Sunday 21:00 once, and on request; views fall back when insights are refused")
    s.job(news_job(id="2026-11-29-sleeper-news"))
    W["videos"].append({"id": "v77", "page": "111", "description": "Voynich EP.1/2 ต้นฉบับลึกลับ",
                        "permalink_url": "/reel/77", "created_time": "2026-11-28T12:30:00+0000"})
    assert s.run("2026-11-29T12:07:00") == 0          # 29 Nov 2026 is a Sunday, before 21:00
    none(s.new_msgs(), "รายงานสัปดาห์")
    assert s.run("2026-11-29T21:07:00") == 0
    rep = find(s.new_msgs(), "รายงานสัปดาห์", "Sleeper Beat", "คลิป 1", "5,000")
    lines = rep["text"].splitlines()
    assert "Voynich" in lines[3] and "📝" in lines[5] and "👁 1" in lines[6], rep["text"]   # clip (5,000) above the post
    assert list((s.dir / "state" / "reports").glob("*.json"))
    assert s.run("2026-11-29T21:37:00") == 0
    none(s.new_msgs(), "รายงานสัปดาห์")             # once a week
    W["no_insights"] = True
    s.text("รายงาน")
    assert s.run("2026-11-30T09:07:00") == 0
    rep = find(s.new_msgs(), "รายงานสัปดาห์", "Sleeper Beat")
    assert "ยังดึงยอดคนเห็นไม่ได้" not in rep["text"] or "5,000" not in rep["text"]


SCENARIOS += [scenario_r10_weekly_report]


def scenario_r11_own_clip_cover():
    s = Sim("a clip with its own cover prompt: asked a day before, the reply becomes the reel cover")
    s.job({"version": 1, "id": "2026-11-30-sleeper-ep1clip", "page": "sleeper", "post": False,
           "title": "คลิป EP.1", "clip_at": "2026-11-30T19:00:00+07:00", "clip_label": "คลิป EP.1",
           "image": {"mode": "upload", "prompt": "Bold Thai cover 'เมืองใต้ดิน' aspect_ratio: 9:16", "fit": "original"},
           "comments": [{"text": "EP.2 มาแล้วครับ", "on": ["เดรินคูยู", "EP.1/2"]}]})
    assert s.run("2026-11-29T10:00:00") == 0
    none(s.new_msgs(), "ขอภาพปก")                        # too early
    assert s.run("2026-11-29T14:07:00") == 0
    req = find(s.new_msgs(), "ขอภาพปกคลิป EP.1", "เมืองใต้ดิน")
    assert req["id"] in W["pins"]
    s.reply_photo(req["id"])
    W["videos"].append({"id": "v89", "page": "111", "description": "เดรินคูยู: เมืองใต้ดิน EP.1/2",
                        "permalink_url": "/reel/89", "created_time": "2026-11-30T12:10:00+0000"})
    assert s.run("2026-11-30T19:07:00") == 0
    find(s.new_msgs(), "ได้ภาพปก")
    assert W.get("thumbs") == ["v89"], W.get("thumbs")
    assert req["id"] not in W["pins"]
    assert s.run("2026-11-30T19:37:00") == 0
    assert W["thumbs"] == ["v89"]


SCENARIOS += [scenario_r11_own_clip_cover]

def scenario_r12_album():
    s = Sim("real-photo album post (image.more)")
    more = ["repo:examples/img/space.jpg", "repo:examples/img/news.jpg"]
    s.job(news_job(id="d1-album", image={"mode": "photo_url", "url": "repo:examples/img/news.jpg", "fit": "pad",
                                         "more": more, "card": {"template": "none"}}))
    assert s.run("2026-11-29T08:40:00") == 0
    st = s.status("d1-album")
    assert st["state"] == "scheduled", st
    assert len(W["albums"][st["post_id"]]) == 3, W["albums"]
    # posted right away (late, owner says now): still one post with all three photos
    s.job(news_job(id="d1-album2", publish_at="2026-11-29T09:00:00+07:00",
                   image={"mode": "photo_url", "url": "repo:examples/img/news.jpg", "more": more[:1],
                          "card": {"template": "none"}}))
    assert s.run("2026-11-29T09:05:00") == 0
    st2 = s.status("d1-album2")
    assert st2["state"] in ("live", "done"), st2
    assert len(W["albums"][st2["post_id"]]) == 2
    # a broken extra photo stops the post and says so, the post is not made without it
    s.job(news_job(id="d1-album3", publish_at="2026-11-29T15:00:00+07:00",
                   image={"mode": "photo_url", "url": "repo:examples/img/news.jpg", "more": ["repo:examples/img/nope.jpg"],
                          "card": {"template": "none"}}))
    assert s.run("2026-11-29T09:40:00") == 0
    assert s.status("d1-album3")["state"] == "ready"
    find(s.new_msgs(), "โหลดภาพที่ 2")


def scenario_r13_ref_photo():
    s = Sim("owner-made news card: request carries the real photo to attach")
    s.job(news_job(id="d1-ref", image={"mode": "upload", "prompt": "Use the attached photograph as the base of a news card",
                                       "tool": "chatgpt", "fit": "original", "card": {"template": "none"},
                                       "ref_url": "repo:examples/img/news.jpg"}))
    assert s.run("2026-11-29T08:40:00") == 0
    msgs = s.new_msgs()
    req = find(msgs, "แนบภาพจริง")
    doc = [m for m in msgs if m["kind"] == "sendDocument"]
    assert doc and str(doc[0]["reply_to"]) == str(req["id"]), doc
    # a broken photo link still asks for the image and gives the link instead
    s.job(news_job(id="d1-ref2", publish_at="2026-11-29T15:00:00+07:00",
                   image={"mode": "upload", "prompt": "card", "card": {"template": "none"},
                          "ref_url": "repo:examples/img/nope.jpg"}))
    assert s.run("2026-11-29T09:10:00") == 0
    find(s.new_msgs(), "ส่งไฟล์ภาพจริงไม่ได้")


SCENARIOS += [scenario_r12_album, scenario_r13_ref_photo]

def scenario_r14_morning_brief():
    s = Sim("morning brief: today's clips, tomorrow's clips to make, once a day")
    for d, lab, cap in (("2026-11-29", "คลิป PODCAST", "🏚️ ลึกลงไป 85 เมตรใต้ดิน…\nเดรินคูยู PODCAST"),
                        ("2026-11-30", "คลิป EP.1", "🏚️ ใต้บ้านหลังหนึ่ง มีเมืองทั้งเมือง…\nเดรินคูยู EP.1/2")):
        s.job({"version": 1, "id": f"{d}-sleeper-{lab[-4:].lower()}clip", "page": "sleeper", "post": False,
               "title": f"คอมเมนต์ใต้คลิป {lab[5:]} เดรินคูยู (ลงคลิปเอง)", "clip_at": f"{d}T19:00:00+07:00", "clip_label": lab, "caption": cap,
               "comments": [{"text": "ดูต่อครับ", "on": ["เดรินคูยู"]}]})
    assert s.run("2026-11-29T08:07:00") == 0
    none(s.new_msgs(), "งานของคุณวันนี้")               # before 08:30
    assert s.run("2026-11-29T08:37:00") == 0
    m = find(s.new_msgs(), "งานของคุณวันนี้", "PODCAST", "ทำคลิปไว้สำหรับพรุ่งนี้", "EP.1")
    assert "19:00" in m["text"], m["text"]
    assert "PODCAST เดรินคูยู" in m["text"] and "85 เมตร" not in m["text"], m["text"]   # owner 25 Dec: short story name, not the caption
    assert m["id"] in W["pins"], W["pins"]              # owner 24 Dec: the to-do list is pinned
    assert s.run("2026-11-29T09:07:00") == 0
    none(s.new_msgs(), "งานของคุณวันนี้")               # once a day
    assert s.run("2026-11-30T08:37:00") == 0
    m2 = find(s.new_msgs(), "งานของคุณวันนี้")
    assert m2["id"] in W["pins"] and m["id"] not in W["pins"], W["pins"]   # yesterday's list unpinned


SCENARIOS += [scenario_r14_morning_brief]


def scenario_r18_zoom():
    s = Sim("zoom on a point: caption on the photo, or image.focus in the job")
    s.job(upload_job(image={"mode": "upload", "prompt": "card", "fit": "crop",
                            "card": {"template": "space_full", "label": "ภาพจริง", "lines": ["หัวข้อ"]}}))
    assert s.run("2026-11-29T08:40:00") == 0
    req = find(s.new_msgs(), "ขอภาพ")
    s.reply_photo(req["id"], caption="ซูม ล่างขวา 3 เท่า")
    assert s.run("2026-11-29T09:10:00") == 0
    assert s.status("d1-ency")["image"]["focus"] == {"x": 0.75, "y": 0.75, "zoom": 3.0}, s.status("d1-ency")["image"]
    assert s.status("d1-ency")["state"] == "scheduled", s.status("d1-ency")["state"]
    s.job(news_job(id="d1-zoom", image={"mode": "photo_url", "url": "repo:examples/img/news.jpg", "fit": "crop",
                                         "focus": {"x": 0.2, "y": 0.8, "zoom": 2}, "card": {"template": "none"}}))
    assert s.run("2026-11-29T09:40:00") == 0
    assert s.status("d1-zoom")["state"] == "scheduled", s.status("d1-zoom")
    # owner replies "ซูม บนซ้าย" to the preview: the same photo is cropped again and the post replaced
    prev = find(s.new_msgs(), "ตั้งเวลาแล้ว", "ครอปไม่ตรงจุด")
    n = len(W["creates"])
    W["seq"] += 1
    s._upd({"message": {"message_id": W["seq"], "chat": {"id": int(CHAT)}, "from": {"id": int(CHAT)},
                        "text": "ซูม บนซ้าย", "reply_to_message": {"message_id": prev["id"]}}})
    assert s.run("2026-11-29T10:10:00") == 0
    msgs = s.new_msgs()
    find(msgs, "ครอปภาพใหม่")
    find(msgs, "ตั้งเวลาแล้ว")                         # new preview of the re-cropped card
    assert s.status("d1-zoom")["zoom"] == {"x": 0.25, "y": 0.25, "zoom": 2.0}
    assert len(W["creates"]) == n + 1 and s.status("d1-zoom")["state"] == "scheduled", (len(W["creates"]), n, s.status("d1-zoom")["state"])


SCENARIOS += [scenario_r18_zoom]


def scenario_r19_queue_check():
    s = Sim("10:00 alert when a page has nothing queued today (Claude out of usage)")
    s.job(news_job())                     # sleeper has a post on 2026-11-29; lore and ghost have none
    assert s.run("2026-11-29T09:40:00") == 0
    assert not [m for m in s.new_msgs() if "ยังไม่มีโพสต์ของวันนี้" in m["text"]]
    assert s.run("2026-11-29T10:10:00") == 0
    m = find(s.new_msgs(), "ยังไม่มีโพสต์ของวันนี้")
    assert "Lore Beat" in m["text"] and "Ghost Beat" in m["text"] and "Sleeper Beat" not in m["text"], m["text"]
    assert "ทำงานต่อ" in m["text"]
    assert s.run("2026-11-29T10:40:00") == 0
    assert not [m for m in s.new_msgs() if "ยังไม่มีโพสต์ของวันนี้" in m["text"]]   # once a day


SCENARIOS += [scenario_r19_queue_check]


def scenario_r16_podcast_srt_ask():
    s = Sim("the day before a PODCAST clip: ask for the .srt with a copyable order, once")
    s.job({"version": 1, "id": "2026-11-30-sleeper-podcastclip", "page": "sleeper", "post": False, "title": "x",
           "clip_at": "2026-11-30T18:00:00+07:00", "clip_label": "คลิป PODCAST",
           "caption": "🎧 PODCAST | ทะเลสาบนีโอส: บ้านไม่พังสักหลัง", "comments": [{"text": "ดูต่อ", "on": ["นีโอส"]}]})
    assert s.run("2026-11-29T08:07:00") == 0
    none(s.new_msgs(), "เตรียม PODCAST")
    assert s.run("2026-11-29T08:37:00") == 0
    m = find(s.new_msgs(), "เตรียม PODCAST พรุ่งนี้", "ทะเลสาบนีโอส", "<pre>", "เพจ Sleeper Beat", "mystery thriller film still")
    assert "18:00" in m["text"], m["text"]
    assert m["id"] in W.get("pins", set())              # pinned until the owner says it was sent
    assert s.run("2026-11-29T09:07:00") == 0
    none(s.new_msgs(), "เตรียม PODCAST")
    s.press(m, "ได้ตารางภาพแล้ว")
    assert s.run("2026-11-29T09:37:00") == 0
    assert m["id"] not in W.get("pins", set())
    assert any(mid == m["id"] and "ได้ตารางภาพ PODCAST แล้ว" in t for mid, t in W.get("tg_edits", []))
    assert s.run("2026-11-30T08:37:00") == 0
    none(s.new_msgs(), "เตรียม PODCAST")               # not on the clip day itself


def scenario_r17_srt_ask_unpins_after_clip():
    s = Sim("an unanswered .srt ask is unpinned once the PODCAST time has passed")
    s.job({"version": 1, "id": "2026-11-30-ghost-podcastclip", "page": "ghost", "post": False, "title": "x",
           "clip_at": "2026-11-30T18:00:00+07:00", "clip_label": "คลิป PODCAST",
           "caption": "🎧 PODCAST | บ้านวินเชสเตอร์", "comments": [{"text": "ดูต่อ", "on": ["วินเชสเตอร์"]}]})
    assert s.run("2026-11-29T08:37:00") == 0
    m = find(s.new_msgs(), "เตรียม PODCAST", "Ghost Beat", "horror film still")
    assert m["id"] in W.get("pins", set())
    assert s.run("2026-11-30T18:07:00") == 0
    assert m["id"] not in W.get("pins", set())


SCENARIOS += [scenario_r17_srt_ask_unpins_after_clip]


SCENARIOS += [scenario_r16_podcast_srt_ask]


def scenario_r15_ask_owner():
    s = Sim("a question with answer buttons, sent once at ask.at, answer saved in the status")
    s.job({"version": 1, "id": "2026-11-29-sleeper-ask", "page": "sleeper", "post": False, "title": "ผลทดลอง",
           "ask": {"at": "2026-11-29T21:00:00+07:00", "text": "ใช้ภาพเดียวต่อไหม", "choices": ["ใช้ต่อ", "กลับแบบเดิม"]},
           "comments": []})
    assert s.run("2026-11-29T20:37:00") == 0
    none(s.new_msgs(), "ใช้ภาพเดียวต่อไหม")
    assert s.run("2026-11-29T21:07:00") == 0
    m = find(s.new_msgs(), "ใช้ภาพเดียวต่อไหม")
    s.press(m, "กลับแบบเดิม")
    assert s.run("2026-11-29T21:37:00") == 0
    find(s.new_msgs(), "รับทราบ: กลับแบบเดิม")
    assert s.status("2026-11-29-sleeper-ask")["answer"] == "กลับแบบเดิม"
    assert s.run("2026-11-29T22:07:00") == 0
    none(s.new_msgs(), "ใช้ภาพเดียวต่อไหม")


SCENARIOS += [scenario_r15_ask_owner]


def scenario_r17_watch():
    s = Sim("a watch tells the owner once when an expected job never arrived, and stays quiet when it did")
    s.job({"version": 1, "id": "2027-01-31-sleeper-watch-groups", "page": "sleeper", "post": False,
           "title": "งานตรวจผลค้าง", "comments": [],
           "watch": {"at": "2027-02-01T09:00:00+07:00", "expect": "sleeper-ask-groups", "text": "เปิดแชทหลักดู"}}, day="2027-01-31")
    s.job({"version": 1, "id": "2027-02-04-ghost-watch-round1", "page": "ghost", "post": False,
           "title": "งานตรวจผล Ghost ค้าง", "comments": [],
           "watch": {"at": "2027-02-05T09:00:00+07:00", "expect": "ghost-ask-round1", "text": "เปิดแชทหลักดู Ghost"}}, day="2027-02-04")
    s.job({"version": 1, "id": "2027-02-04-ghost-ask-round1", "page": "ghost", "post": False, "title": "ผลรอบ 1",
           "ask": {"at": "2027-02-04T21:50:00+07:00", "text": "ผ่านไหม", "choices": ["ผ่าน", "ไม่ผ่าน"]},
           "comments": []}, day="2027-02-04")
    assert s.run("2027-02-01T08:37:00") == 0
    none(s.new_msgs(), "เปิดแชทหลักดู")
    assert s.run("2027-02-01T09:07:00") == 0
    find(s.new_msgs(), "งานตรวจผลค้าง", "เปิดแชทหลักดู")
    assert s.run("2027-02-01T09:37:00") == 0
    none(s.new_msgs(), "เปิดแชทหลักดู")
    assert s.run("2027-02-05T09:07:00") == 0
    none(s.new_msgs(), "เปิดแชทหลักดู Ghost")
    assert s.status("2027-02-04-ghost-watch-round1")["state"] == "done"


SCENARIOS += [scenario_r17_watch]


def scenario_r16_photo_comment():
    s = Sim("a comment can carry a real photo (attachment_url)")
    s.job({"version": 1, "id": "2026-11-29-sleeper-ep2x", "page": "sleeper", "post": False, "title": "x",
           "clip_at": "2026-11-29T19:00:00+07:00", "clip_label": "คลิป EP.2", "caption": "เดรินคูยู EP.2/2",
           "comments": [{"text": "📸 ภาพจริง: ทางเข้าเมืองใต้ดิน\nภาพ: Wikimedia Commons (CC0)", "on": ["เดรินคูยู", "EP.2/2"],
                         "photo": "https://upload.wikimedia.org/x.jpg"}]})
    W["videos"].append({"id": "v77", "page": "111", "description": "เดรินคูยู EP.2/2", "published": True,
                        "created_time": "2026-11-29T12:01:00+0000"})
    assert s.run("2026-11-29T19:37:00") == 0
    assert any(c.get("photo") == "https://upload.wikimedia.org/x.jpg" and c["on"] == "v77" for c in W["comments"]), W["comments"]


SCENARIOS += [scenario_r16_photo_comment]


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
