"""Facebook Graph API calls for one Page. In DRY_RUN nothing is written; reads still work."""
import time

import requests

from . import config


class FBError(Exception):
    def __init__(self, message: str, code=None):
        super().__init__(message)
        self.code = code


TRANSIENT_CODES = {1, 2, 4, 17, 32, 341, 368}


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
        if not self.ready:
            raise FBError(f"ยังไม่ได้ใส่ FB_PAGE_ID/FB_PAGE_TOKEN ของ {config.PAGES.get(self.page, self.page)}")
        params = dict(params or {})
        params["access_token"] = self.token
        url = f"{self.base}/{path.lstrip('/')}"
        try:
            if method == "GET":
                r = requests.get(url, params=params, timeout=60)
            elif method == "DELETE":
                r = requests.delete(url, params=params, timeout=60)
            else:
                r = requests.post(url, data=params, files=files, timeout=120)
        except requests.RequestException as e:
            if retry:
                time.sleep(3)
                return self._call(method, path, params, files, retry=False)
            raise FBError(f"ต่อ Facebook ไม่ได้: {type(e).__name__}") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
            err = (data or {}).get("error", {}) if isinstance(data, dict) else {}
            code = err.get("code")
            msg = err.get("message") or f"HTTP {r.status_code}"
            if retry and (code in TRANSIENT_CODES or r.status_code >= 500):
                time.sleep(5)
                return self._call(method, path, params, files, retry=False)
            raise FBError(f"Facebook ตอบว่า: {msg} (code {code})", code)
        return data

    # --- writes (callers skip these in DRY_RUN) ---
    def create_photo(self, jpeg: bytes, caption: str, publish_ts: int | None) -> dict:
        params = {"caption": caption}
        if publish_ts:
            params.update(published="false", scheduled_publish_time=str(publish_ts),
                          unpublished_content_type="SCHEDULED")
        files = {"source": ("image.jpg", jpeg, "image/jpeg")}
        data = self._call("POST", f"{self.page_id}/photos", params, files)
        return {"object_id": str(data.get("id", "")), "post_id": str(data.get("post_id", "") or "")}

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

    def comment(self, object_id: str, message: str) -> str:
        data = self._call("POST", f"{object_id}/comments", {"message": message})
        return str(data.get("id", ""))

    # --- reads ---
    def post_info(self, post_id: str) -> dict:
        """{'published': True/False/None, 'link': permalink or ''}."""
        data = self._call("GET", post_id, {"fields": "is_published,permalink_url"})
        val = data.get("is_published")
        link = str(data.get("permalink_url") or "")
        if link.startswith("/"):
            link = "https://www.facebook.com" + link
        return {"published": bool(val) if val is not None else None, "link": link}

    def videos(self) -> list[dict]:
        """The Page's own videos and reels, newest first: {id, description, link, created}."""
        if self._videos is not None:
            return self._videos
        found = {}
        for edge in ("video_reels", "videos"):
            try:
                data = self._call("GET", f"{self.page_id}/{edge}",
                                  {"fields": "id,description,title,permalink_url,created_time", "limit": "50"})
            except FBError:
                continue
            for v in data.get("data", []) or []:
                vid = str(v.get("id", ""))
                if not vid or vid in found:
                    continue
                link = str(v.get("permalink_url") or "")
                if link.startswith("/"):
                    link = "https://www.facebook.com" + link
                if not link:
                    link = f"https://www.facebook.com/{vid}"
                found[vid] = {"id": vid, "description": " ".join(str(v.get(k) or "") for k in ("title", "description")).strip(),
                              "link": link, "created": str(v.get("created_time") or "")}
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
            text = v["description"].lower()
            if all(w in text for w in words):
                return v
        return None
