"""Telegram Bot API (polling with getUpdates, no webhook needed)."""
import html
import json
import re
import time

import requests

from . import config, util

MAX_TEXT = 4000


class TGError(Exception):
    pass


def plain(text: str) -> str:
    """HTML message -> plain text (used when Telegram rejects the formatting)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


class TG:
    def __init__(self):
        self.token = config.TG_TOKEN
        self.chat = config.TG_CHAT

    @property
    def ready(self) -> bool:
        return bool(self.token and self.chat)

    def _call(self, method: str, params=None, files=None, retry=True):
        if not self.token:
            raise TGError("ยังไม่ได้ใส่ TELEGRAM_BOT_TOKEN")
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            r = requests.post(url, data=params or {}, files=files, timeout=60)
            data = r.json()
        except (requests.RequestException, ValueError) as e:  # never str(e): it holds the URL with the token
            if retry:
                time.sleep(3)
                return self._call(method, params, files, retry=False)
            raise TGError(f"ต่อ Telegram ไม่ได้ ({method}): {type(e).__name__}") from None
        if not data.get("ok"):
            if retry and data.get("error_code") == 429:
                time.sleep(int((data.get("parameters") or {}).get("retry_after", 3)) + 1)
                return self._call(method, params, files, retry=False)
            raise TGError(f"Telegram ตอบว่า ({method}): {util.scrub(data.get('description'))}")
        return data.get("result")

    @staticmethod
    def _markup(buttons):
        if not buttons:
            return None
        def one(t, d):  # "url:https://..." makes a link button, anything else a callback button
            return {"text": t, "url": d[4:]} if str(d).startswith("url:") else {"text": t, "callback_data": d}
        return json.dumps({"inline_keyboard": [[one(t, d) for t, d in row] for row in buttons]})

    def send(self, text: str, buttons=None, reply_to=None) -> int | None:
        params = {"chat_id": self.chat, "text": util.cut16(text, MAX_TEXT), "parse_mode": "HTML",
                  "disable_web_page_preview": "true"}
        if reply_to:
            params["reply_to_message_id"] = str(reply_to)
            params["allow_sending_without_reply"] = "true"
        mk = self._markup(buttons)
        if mk:
            params["reply_markup"] = mk
        try:
            res = self._call("sendMessage", params)
        except TGError as err:
            if "parse" not in str(err).lower():
                raise
            params.pop("parse_mode")  # a formatting slip must not lose the message
            params["text"] = util.cut16(plain(text), MAX_TEXT)
            res = self._call("sendMessage", params)
        return (res or {}).get("message_id")

    def send_photo(self, path, caption: str, buttons=None) -> int | None:
        params = {"chat_id": self.chat, "caption": util.cut16(caption, 1024), "parse_mode": "HTML"}
        mk = self._markup(buttons)
        if mk:
            params["reply_markup"] = mk
        data = open(path, "rb").read()
        try:
            res = self._call("sendPhoto", params, files={"photo": ("card.jpg", data, "image/jpeg")})
        except TGError as err:
            if "parse" not in str(err).lower():
                raise
            params.pop("parse_mode")
            params["caption"] = util.cut16(plain(caption), 1024)
            res = self._call("sendPhoto", params, files={"photo": ("card.jpg", data, "image/jpeg")})
        return (res or {}).get("message_id")

    def send_file(self, data: bytes, filename: str, caption: str, reply_to=None) -> int | None:
        """Send bytes as a document (full quality, the owner can save and attach it elsewhere)."""
        params = {"chat_id": self.chat, "caption": util.cut16(plain(caption), 1024)}
        if reply_to:
            params["reply_to_message_id"] = str(reply_to)
            params["allow_sending_without_reply"] = "true"
        res = self._call("sendDocument", params, files={"document": (filename, data, "application/octet-stream")})
        return (res or {}).get("message_id")

    def updates(self, offset: int) -> list[dict]:
        res = self._call("getUpdates", {"offset": str(offset), "timeout": "0",
                                        "allowed_updates": json.dumps(["message", "callback_query"])})
        return res or []

    def download(self, file_id: str) -> bytes:
        info = self._call("getFile", {"file_id": file_id})
        path = (info or {}).get("file_path")
        if not path:
            raise TGError("Telegram ไม่ให้ไฟล์ภาพ")
        try:
            r = requests.get(f"https://api.telegram.org/file/bot{self.token}/{path}", timeout=120)
        except requests.RequestException as e:  # the URL holds the token: report the type only
            raise TGError(f"โหลดภาพจาก Telegram ไม่ได้ ({type(e).__name__})") from None
        if r.status_code != 200:
            raise TGError(f"โหลดภาพจาก Telegram ไม่ได้ (HTTP {r.status_code})")
        return r.content

    def answer(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})
        except TGError:
            pass

    def edit(self, msg_id, text: str) -> bool:
        """Rewrite one of our messages (its buttons go away). False when Telegram refuses."""
        params = {"chat_id": self.chat, "message_id": str(msg_id), "text": util.cut16(text, MAX_TEXT),
                  "parse_mode": "HTML", "disable_web_page_preview": "true"}
        try:
            self._call("editMessageText", params)
            return True
        except TGError:
            return False

    def pin(self, msg_id) -> bool:
        try:
            self._call("pinChatMessage", {"chat_id": self.chat, "message_id": str(msg_id),
                                          "disable_notification": "true"})
            return True
        except TGError:
            return False

    def unpin(self, msg_id) -> None:
        try:
            self._call("unpinChatMessage", {"chat_id": self.chat, "message_id": str(msg_id)})
        except TGError:
            pass

    def clear_buttons(self, msg_id) -> None:
        try:
            self._call("editMessageReplyMarkup", {"chat_id": self.chat, "message_id": str(msg_id),
                                                  "reply_markup": json.dumps({"inline_keyboard": []})})
        except TGError:
            pass
