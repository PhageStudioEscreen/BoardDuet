"""Short-lived, display-only messages. Not part of the device log or artifact store."""
import base64
import re
import struct
import threading
import time
import uuid
from collections import deque

from boardduet.core import Fault, require

MAX_IMAGE = 720 * 1024  # Fits in one existing 1 MiB JSON request after Base64.
MAX_NOTICES = 100


def image_type(data):
    """Identify static raster headers and bound dimensions before browser decoding."""
    invalid = "仅支持静态 PNG 或 JPEG 图片"
    if data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        require(len(data) >= 45 and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
                and b"IDAT" in data and b"acTL" not in data, "BAD_IMAGE", invalid)
        width, height = struct.unpack_from(">II", data, 16)
        mime = "image/png"
    elif data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        # Skip JPEG metadata by segment length; never use filenames or supplied MIME.
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 0xff:
            marker = data[pos + 1]
            if marker == 0xff:
                pos += 1
                continue
            size = int.from_bytes(data[pos+2:pos+4], "big")
            require(size >= 2 and pos + 2 + size <= len(data), "BAD_IMAGE", invalid)
            if marker in (0xc0, 0xc1, 0xc2):
                require(size >= 8 and b"\xff\xda" in data[pos+2+size:], "BAD_IMAGE", invalid)
                height, width = struct.unpack_from(">HH", data, pos + 5)
                break
            require(marker != 0xda, "BAD_IMAGE", invalid)
            pos += 2 + size
        else:
            raise Fault("BAD_IMAGE", invalid)
        mime = "image/jpeg"
    else:
        raise Fault("BAD_IMAGE", invalid)
    require(0 < width <= 4096 and 0 < height <= 4096 and width * height <= 9_000_000,
            "BAD_IMAGE", "图片每边不能超过 4096 像素，总像素不能超过 900 万")
    return mime


class Notices:
    def __init__(self):
        self.lock = threading.RLock()
        self.rows = deque(maxlen=MAX_NOTICES)

    def publish(self, session, params, *, program=None):
        require(isinstance(session, str) and re.fullmatch(r"[\w-]{1,64}", session),
                "BAD_INPUT", "会话名无效")
        require(set(params) <= {"board", "title", "text", "image"}, "BAD_INPUT", "提示只能包含标题、文字和图片")
        title, text = params.get("title", ""), params.get("text", "")
        require(isinstance(title, str) and len(title) <= 80 and isinstance(text, str) and len(text) <= 2000
                and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", title + text)
                and "\n" not in title and "\r" not in title, "BAD_INPUT", "标题限 80 字单行，正文限 2000 字纯文本")
        image, mime = b"", ""
        if "image" in params:
            encoded = params["image"]
            require(isinstance(encoded, str) and 0 < len(encoded) <= MAX_IMAGE * 4 // 3,
                    "BAD_IMAGE", "图片不能为空或超过 720 KiB")
            try:
                image = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise Fault("BAD_IMAGE", "图片编码无效") from exc
            mime = image_type(image)
        require(text.strip() or image, "BAD_INPUT", "请提供文字或图片")
        with self.lock:
            row = dict(id=uuid.uuid4().hex, ts=time.time(), session=session, title=title.strip(),
                       text=text.strip(), mime=mime)
            if program:
                row["program"] = program
            self.rows.appendleft((row, image))
            return {"id": row["id"], "ts": row["ts"]}

    def head(self):
        with self.lock:
            return self.rows[0][0]["id"] if self.rows else ""

    def messages(self):
        with self.lock:
            return [row for row, _ in self.rows]

    def image(self, key):
        with self.lock:
            for row, data in self.rows:
                if row["id"] == key and data:
                    return data, row["mime"]
        raise Fault("NOT_FOUND", "图片已清除或已超出保留范围")

    def clear(self, through=None):
        with self.lock:
            if through is None:
                self.rows.clear()
            else:
                # Don't silently erase a concurrent message the user hasn't seen.
                require(through == self.head(), "STALE_NOTICES", "有新提示到达，请查看后再清空")
                self.rows.clear()
