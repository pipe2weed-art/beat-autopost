"""Facebook Graph API calls for one Page. Callers never write in DRY_RUN; reads still work."""
import json
import time

import requests

from . import config, util


class FBError(Exception):
    def __init__(self, message: str, code=None, subcode=None, ambiguous=False):
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.ambiguous = ambiguous  # the request may have worked even though we got an error

    @property
    def gone(self) -> bool:
        """The object does not exist (deleted on the page, or never made)."""
        return self.code == 100 and (self.subcode == 33 or "does not exist" in str(self).lower())

    @property
    def auth(self) -> bool:
        return self.code == 190


RATE_CODES = {4, 17, 32, 341, 368, 613}   # Facebook refused before doing anything: safe to try later
UNSURE_CODES = {1, 2}                       # "unknown error" / "service unavailable": may or may not have happened


class FB:
    def __init__(self, page: str):
        self.page = page
        self.page_id = config.page_id(page)
        self.token = config.page_token(page)
        self.base = f"https://graph.facebook.com/{config.GRAPH_VERSION}"
        self._videos = None

    @property
    def ready(self) -> bool:
        return bool(self.page_id and self.token)

    def _call(self, method: str, path: str, params=None, files=None, retry=True):
        """GET and DELETE are retried once. POST is never retried here: a POST that timed out may have
        worked, so it comes back as an 'ambiguous' error and the runner checks the page before trying again."""
        if not self.ready:
            raise FBError(f"ยังไม่ได้ใส่ FB_PAGE_ID/FB_PAGE_TOKEN ของ {config.PAGES.get(self.page, self.page)}")
        params = dict(params or {})
        params["access_token"] = self.token
        url = f"{self.base}/{path.lstrip('/')}"
        can_retry = retry and method in ("GET", "DELETE")
        try:
            if method == "GET":
                r = requests.get(url, params=params, timeout=60)
            elif method == "DELETE":
                r = requests.delete(url, params=params, timeout=60)
            else:
                r = requests.post(url, data=params, files=files, timeout=120)
        except requests.RequestException as e:
            if can_retry:
                time.sleep(3)
                return self._call(method, path, params, files, retry=False)
            raise FBError(f"ต่อ Facebook ไม่ได้ ({type(e).__name__})", ambiguous=method == "POST") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
            err = (data or {}).get("error", {}) if isinstance(data, dict) else {}
            code, sub = err.get("code"), err.get("error_subcode")
            msg = util.scrub(err.get("message") or f"HTTP {r.status_code}")
            unsure = r.status_code >= 500 or code in UNSURE_CODES
            if can_retry and (unsure or code in RATE_CODES):
                time.sleep(5)
                return self._call(method, path, params, files, retry=False)
            raise FBError(f"Facebook ตอบว่า: {msg} (code {code})", code, sub,
                          ambiguous=method == "POST" and unsure)
        return data

    # --- writes (callers skip these in DRY_RUN) ---
    def create_photo(self, jpeg: bytes, caption: str, publish_ts: int | None, more: list | None = None) -> dict:
        """Post now: one photo upload. Scheduled (the way Meta documents it, so it shows in Business Suite):
        upload the photo as temporary + unpublished, then make a scheduled /feed post with it attached.
        With `more` (extra JPEGs) every photo is uploaded unpublished and one /feed post carries them all."""
        files = {"source": ("image.jpg", jpeg, "image/jpeg")}
        if not publish_ts and not more:
            data = self._call("POST", f"{self.page_id}/photos", {"caption": caption}, files)
            return {"object_id": str(data.get("id", "")), "post_id": str(data.get("post_id", "") or "")}
        ids = []
        for i, img in enumerate([jpeg] + list(more or [])):
            up = self._call("POST", f"{self.page_id}/photos", {"published": "false", "temporary": "true"},
                            {"source": (f"image{i}.jpg", img, "image/jpeg")})
            photo_id = str(up.get("id", ""))
            if not photo_id:
                raise FBError("Facebook ไม่ส่ง id ของภาพกลับมา")
            ids.append(photo_id)
        params = {"message": caption}
        for i, pid in enumerate(ids):
            params[f"attached_media[{i}]"] = json.dumps({"media_fbid": pid})
        if publish_ts:
            params.update(published="false", scheduled_publish_time=str(publish_ts),
                          unpublished_content_type="SCHEDULED")
        data = self._call("POST", f"{self.page_id}/feed", params)
        pid = str(data.get("id", ""))
        return {"object_id": pid, "post_id": pid}

    def create_photo_story(self, jpeg: bytes) -> str:
        """Post the image as a Page story right now (stories cannot be scheduled). Returns the story's post id.
        The photo is uploaded fresh: Meta does not accept a photo already used in a published post."""
        files = {"source": ("story.jpg", jpeg, "image/jpeg")}
        up = self._call("POST", f"{self.page_id}/photos", {"published": "false"}, files)
        photo_id = str(up.get("id", ""))
        if not photo_id:
            raise FBError("Facebook ไม่ส่ง id ของภาพสตอรี่กลับมา")
        data = self._call("POST", f"{self.page_id}/photo_stories", {"photo_id": photo_id})
        return str(data.get("post_id") or data.get("id") or "")

    def create_text(self, message: str, publish_ts: int | None) -> dict:
        params = {"message": message}
        if publish_ts:
            params.update(published="false", scheduled_publish_time=str(publish_ts),
                          unpublished_content_type="SCHEDULED")
        data = self._call("POST", f"{self.page_id}/feed", params)
        pid = str(data.get("id", ""))
        return {"object_id": pid, "post_id": pid}

    def delete(self, object_id: str) -> None:
        self._call("DELETE", object_id)

    def comment(self, object_id: str, message: str, photo: str = "") -> str:
        params = {"message": message}
        if photo:
            params["attachment_url"] = photo  # Facebook fetches the image and shows it in the comment
        data = self._call("POST", f"{object_id}/comments", params)
        return str(data.get("id", ""))

    def set_thumbnail(self, video_id: str, jpeg: bytes) -> None:
        self._call("POST", f"{video_id}/thumbnails", {"is_preferred": "true"},
                   files={"source": ("cover.jpg", jpeg, "image/jpeg")})

    def edit_comment(self, comment_id: str, message: str) -> None:
        self._call("POST", comment_id, {"message": message})

    # --- reads ---
    def post_info(self, post_id: str) -> dict:
        """{'published': True/False/None, 'link': permalink or ''}. Raises FBError (see .gone)."""
        data = self._call("GET", post_id, {"fields": "is_published,permalink_url"})
        val = data.get("is_published")
        return {"published": bool(val) if val is not None else None, "link": self._link(data.get("permalink_url"))}

    def photo_post_id(self, photo_id: str) -> str:
        """The page post behind a photo (Facebook may not fill it in until the post is live)."""
        data = self._call("GET", photo_id, {"fields": "page_story_id"})
        return str(data.get("page_story_id") or "")

    def exists(self, object_id: str) -> bool:
        """False only when Facebook says the object does not exist (which may also mean no access)."""
        try:
            self._call("GET", object_id, {"fields": "id"})
            return True
        except FBError as err:
            if err.gone:
                return False
            raise

    def _pages(self, path: str, params: dict, max_pages: int = 5):
        """All items of a list edge, following Facebook's paging (any failure raises)."""
        data = self._call("GET", path, params)
        for _ in range(max_pages):
            yield from data.get("data", []) or []
            after = ((data.get("paging") or {}).get("cursors") or {}).get("after")
            if not after or not (data.get("paging") or {}).get("next"):
                return
            data = self._call("GET", path, dict(params, after=after))

    def find_post(self, message: str, planned_ts: int | None, exclude=()) -> dict | None:
        """Our own post with exactly this text: {post_id, scheduled_ts, link}, or None.
        A scheduled post counts only if it is set for planned_ts (within 90 s); a live post only if it
        was created in the 30 days before planned_ts or later. Both lists must be read: if either one
        cannot be read this raises, so the caller never takes "not found" for granted.
        `exclude` = post ids that belong to other jobs."""
        want = util.norm_text(message)
        if not want:
            return None
        for p in self._pages(f"{self.page_id}/scheduled_posts",
                             {"fields": "id,message,scheduled_publish_time", "limit": "50"}):
            ts = p.get("scheduled_publish_time")
            if str(p.get("id", "")) in exclude or util.norm_text(p.get("message")) != want:
                continue
            if planned_ts and ts and abs(int(ts) - int(planned_ts)) > 90:
                continue
            return {"post_id": str(p.get("id", "")), "scheduled_ts": int(ts) if ts else None, "link": ""}
        since = int(planned_ts or time.time()) - 30 * 86400
        for p in self._pages(f"{self.page_id}/posts",
                             {"fields": "id,message,created_time,permalink_url", "limit": "50", "since": str(since)}):
            if str(p.get("id", "")) in exclude or util.norm_text(p.get("message")) != want:
                continue
            return {"post_id": str(p.get("id", "")), "scheduled_ts": None, "link": self._link(p.get("permalink_url"))}
        return None

    def list_comments(self, object_id: str) -> list[dict]:
        data = self._call("GET", f"{object_id}/comments",
                          {"fields": "id,message,from", "limit": "100", "filter": "stream", "order": "reverse_chronological"})
        return data.get("data", []) or []

    def like_comment(self, comment_id: str) -> None:
        self._call("POST", f"{comment_id}/likes", {})

    def find_comment(self, object_id: str, message: str) -> str | None:
        """The id of our own comment with this text under the object, if it is already there."""
        want = util.norm_text(message)
        data = self._call("GET", f"{object_id}/comments",
                          {"fields": "id,message,from", "limit": "100", "filter": "stream", "order": "reverse_chronological"})
        for c in data.get("data", []) or []:
            if str((c.get("from") or {}).get("id", "")) == self.page_id and util.norm_text(c.get("message")) == want:
                return str(c.get("id", ""))
        return None

    def videos(self) -> list[dict]:
        """The Page's own videos and reels, newest first: {id, description, link, created}."""
        if self._videos is not None:
            return self._videos
        found = {}
        for edge in ("video_reels", "videos"):
            items = []
            # "published" lets drafts and failed/duplicate uploads be skipped (a draft with the same caption
            # sent people to a link that opened someone else's reel); if the edge refuses the field, read without it
            for fields in ("id,description,title,permalink_url,created_time,published",
                           "id,description,title,permalink_url,created_time"):
                try:  # up to 4 pages of 50 per edge, so older story clips can still be linked
                    items = list(self._pages(f"{self.page_id}/{edge}", {"fields": fields, "limit": "50"}, max_pages=4))
                    break
                except FBError:
                    items = []
            for v in items:
                vid = str(v.get("id", ""))
                if not vid or vid in found or v.get("published") is False:
                    continue
                found[vid] = {"id": vid,
                              "description": " ".join(str(v.get(k) or "") for k in ("title", "description")).strip(),
                              "link": self._link(v.get("permalink_url")) or f"https://www.facebook.com/watch/?v={vid}",
                              "created": str(v.get("created_time") or "")}
        self._videos = sorted(found.values(), key=lambda v: v["created"], reverse=True)
        return self._videos

    def find_video(self, words: list[str], since: str = ""):
        """Newest video/reel whose caption contains every word (ignoring case), made at or after `since`."""
        words = [w.lower() for w in words if w]
        if not words:
            return None
        for v in self.videos():
            if since and v["created"] and v["created"] < since:
                continue
            if all(w in v["description"].lower() for w in words):
                return v
        return None

    @staticmethod
    def _link(link) -> str:
        link = str(link or "")
        return "https://www.facebook.com" + link if link.startswith("/") else link
