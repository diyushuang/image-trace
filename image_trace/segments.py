"""平台无关的消息段模型。

入站段由 `adapter.py` 从 LangBot `MessageChain` 转换而来，供 controllers /
services 按原 AstrBot 插件的鸭子类型接口读取；出站段由插件代码构造，再由
`adapter.to_langbot_chain` 转成 LangBot 消息链发送。
"""

from __future__ import annotations

import base64
import os
import secrets

from .image_delivery import sniff_image_format

_EXT_BY_FORMAT = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "GIF": ".gif",
    "WEBP": ".webp",
    "BMP": ".bmp",
    "TIFF": ".tiff",
    "AVIF": ".avif",
    "HEIF": ".heif",
}


def decode_base64_payload(value: str) -> bytes:
    """解析 `data:...;base64,` / `base64://` / 裸 base64 三种形态。"""
    raw = str(value or "").strip()
    if not raw:
        return b""
    if raw.startswith("base64://"):
        raw = raw[len("base64://") :]
    elif raw.startswith("data:") and ";base64," in raw:
        raw = raw.split(";base64,", 1)[1]
    try:
        return base64.b64decode(raw)
    except Exception:
        return b""


def _write_tmp(data: bytes, tmp_dir: str, tracker: list[str] | None) -> str:
    """写入临时文件；按文件头选真实扩展名，避免图床把 PNG/WebP 存成 .img。"""
    os.makedirs(tmp_dir, exist_ok=True)
    ext = _EXT_BY_FORMAT.get(sniff_image_format(data) or "", ".jpg")
    path = os.path.join(tmp_dir, f"seg_{secrets.token_hex(8)}{ext}")
    with open(path, "wb") as handle:
        handle.write(data)
    if tracker is not None:
        tracker.append(path)
    return path


class Plain:
    """纯文本段。"""

    def __init__(self, text: str = "") -> None:
        self.text = str(text or "")

    def __str__(self) -> str:
        return self.text


class At:
    """@ 段。"""

    def __init__(self, qq=None, *, target=None) -> None:
        self.target = target if target is not None else qq

    def __str__(self) -> str:
        return f"@{self.target}"


class Image:
    """图片段：既表示入站图片（url/file/path/base64），也表示出站图片（url/path/data）。"""

    def __init__(
        self,
        *,
        url: str = "",
        path: str = "",
        data: bytes = b"",
        base64_data: str = "",
        file: str = "",
        tmp_dir: str = "",
        tracker: list[str] | None = None,
    ) -> None:
        self.url = str(url or "")
        self.path = str(path or "")
        self.file = str(file or "")
        self.data = data or b""
        self.base64 = str(base64_data or "")
        self._tmp_dir = tmp_dir
        self._tracker = tracker

    @classmethod
    def fromURL(cls, url: str) -> Image:
        return cls(url=url)

    @classmethod
    def fromFileSystem(cls, path: str) -> Image:
        return cls(path=path)

    @classmethod
    def fromBytes(cls, data: bytes) -> Image:
        return cls(data=data)

    async def convert_to_file_path(self) -> str:
        """把入站图片段落成本地文件；取不到返回空串，由 ImageSource 走 URL 兜底。"""
        if self.path and os.path.isfile(self.path):
            return self.path
        data = self.data
        if not data and self.base64:
            data = decode_base64_payload(self.base64)
        if data and self._tmp_dir:
            return _write_tmp(data, self._tmp_dir, self._tracker)
        return ""

    def __repr__(self) -> str:
        return f"Image(url={self.url!r}, path={self.path!r}, bytes={len(self.data)})"


class Reply:
    """引用消息段：`id` 为被引用消息 ID，`message_str` 为被引用消息纯文本。"""

    def __init__(
        self,
        *,
        id: str = "",
        message_str: str = "",
        chain: list | None = None,
        sender_id=None,
    ) -> None:
        self.id = str(id or "")
        self.message_str = str(message_str or "")
        self.chain = list(chain or [])
        self.sender_id = sender_id

    def __repr__(self) -> str:
        return f"Reply(id={self.id!r}, text={self.message_str!r}, chain={len(self.chain)})"


class File:
    """文件段：入站支持 url / 本地路径 / base64，出站支持 url / path / data。"""

    def __init__(
        self,
        *,
        name: str = "",
        url: str = "",
        path: str = "",
        data: bytes = b"",
        base64_data: str = "",
        file: str = "",
        tmp_dir: str = "",
        tracker: list[str] | None = None,
    ) -> None:
        self.name = str(name or "")
        self.url = str(url or "")
        self.path = str(path or "")
        self.data = data or b""
        self.base64 = str(base64_data or "")
        self.file = str(file or path or "")
        self._tmp_dir = tmp_dir
        self._tracker = tracker

    async def get_file(self, allow_return_url: bool = False) -> str:
        """返回可读取的文件地址：URL 或本地路径。"""
        if self.url:
            return self.url
        if self.file and os.path.isfile(self.file):
            return self.file
        data = self.data
        if not data and self.base64:
            data = decode_base64_payload(self.base64)
        if data and self._tmp_dir:
            return _write_tmp(data, self._tmp_dir, self._tracker)
        return self.file


class Video:
    """视频段（发送时由适配层转成 LangBot File 组件）。"""

    def __init__(self, *, url: str = "", path: str = "") -> None:
        self.url = str(url or "")
        self.path = str(path or "")

    @classmethod
    def fromURL(cls, url: str) -> Video:
        return cls(url=url)

    @classmethod
    def fromFileSystem(cls, path: str) -> Video:
        return cls(path=path)


__all__ = ["At", "File", "Image", "Plain", "Reply", "Video", "decode_base64_payload"]
