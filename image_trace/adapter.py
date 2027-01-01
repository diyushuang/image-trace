"""LangBot 事件/消息适配层。

把 LangBot 的事件（EventListener 的 Person/GroupMessageReceived，或 Tool 调用
的 Session）适配成插件内部 controllers / services 使用的 `LangBotEvent`，
并把插件构造的段模型转换成 LangBot `MessageChain` 发送。
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit

from langbot_plugin.api.entities.builtin.platform import message as lb_message

from . import segments
from .image_delivery import sniff_image_format
from .log import logger

_MIME_BY_FORMAT = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
    "AVIF": "image/avif",
    "HEIF": "image/heif",
}


def bytes_mime(data: bytes) -> str:
    """按文件头推断图片 MIME；识别不了按 JPEG 处理。"""
    return _MIME_BY_FORMAT.get(sniff_image_format(data) or "", "image/jpeg")


def _read_local_bytes(path: str) -> bytes | None:
    try:
        if path and os.path.isfile(path):
            with open(path, "rb") as handle:
                return handle.read()
    except OSError:
        return None
    return None


def _video_name(url: str, fallback: str = "video.mp4") -> str:
    try:
        name = os.path.basename(unquote(urlsplit(str(url or "")).path))
    except Exception:
        name = ""
    return name or fallback


def to_langbot_chain(chain: list) -> lb_message.MessageChain:
    """把插件内部出站段列表转换为 LangBot MessageChain。

    本地文件统一读成 base64 数据 URI 发送：插件运行时与 LangBot Core 可能不在
    同一进程/容器，传本地路径会读不到文件。
    """
    components: list[lb_message.MessageComponent] = []
    for seg in chain or []:
        if isinstance(seg, segments.Plain):
            if seg.text:
                components.append(lb_message.Plain(text=seg.text))
        elif isinstance(seg, segments.Image):
            data = seg.data or (_read_local_bytes(seg.path) if seg.path else None)
            if data:
                encoded = base64.b64encode(data).decode("ascii")
                components.append(
                    lb_message.Image(base64=f"data:{bytes_mime(data)};base64,{encoded}")
                )
            elif seg.url:
                components.append(lb_message.Image(url=seg.url))
        elif isinstance(seg, segments.At):
            if seg.target is not None and str(seg.target).strip():
                components.append(lb_message.At(target=seg.target))
        elif isinstance(seg, segments.File):
            data = seg.data or (_read_local_bytes(seg.path) if seg.path else None)
            if data:
                encoded = base64.b64encode(data).decode("ascii")
                components.append(
                    lb_message.File(
                        name=seg.name or "file",
                        base64=f"data:application/octet-stream;base64,{encoded}",
                    )
                )
            elif seg.url:
                components.append(lb_message.File(name=seg.name, url=seg.url))
        elif isinstance(seg, segments.Video):
            data = _read_local_bytes(seg.path) if seg.path else None
            name = (
                os.path.basename(seg.path)
                if seg.path
                else _video_name(seg.url)
            )
            if data:
                encoded = base64.b64encode(data).decode("ascii")
                components.append(
                    lb_message.File(
                        name=name,
                        base64=f"data:application/octet-stream;base64,{encoded}",
                    )
                )
            elif seg.url:
                components.append(lb_message.File(name=name, url=seg.url))
        elif isinstance(seg, str) and seg:
            components.append(lb_message.Plain(text=seg))
    return lb_message.MessageChain(components)


def convert_inbound_chain(
    message_chain: lb_message.MessageChain,
    *,
    tmp_dir: str,
    tracker: list[str],
) -> list:
    """把 LangBot 入站消息链转换为插件内部段模型。"""
    result: list = []
    for comp in message_chain or []:
        if isinstance(comp, lb_message.Plain):
            result.append(segments.Plain(comp.text))
        elif isinstance(comp, lb_message.Image):
            result.append(
                segments.Image(
                    url=comp.url or "",
                    path=str(comp.path or ""),
                    base64_data=comp.base64 or "",
                    tmp_dir=tmp_dir,
                    tracker=tracker,
                )
            )
        elif isinstance(comp, lb_message.Quote):
            origin = convert_inbound_chain(comp.origin, tmp_dir=tmp_dir, tracker=tracker)
            text = "".join(seg.text for seg in origin if isinstance(seg, segments.Plain))
            reply_id = getattr(comp, "id", None) or getattr(comp, "message_id", None) or ""
            result.append(
                segments.Reply(
                    id=str(reply_id),
                    message_str=text,
                    chain=origin,
                    sender_id=comp.sender_id,
                )
            )
        elif isinstance(comp, lb_message.File):
            result.append(
                segments.File(
                    name=comp.name,
                    url=comp.url,
                    path=str(comp.path or ""),
                    base64_data=comp.base64 or "",
                    tmp_dir=tmp_dir,
                    tracker=tracker,
                )
            )
    return result


@dataclass
class LangBotResult:
    """一次待发送的回复：纯文本或段列表。"""

    text: str | None = None
    chain: list | None = None


class _BaseEvent:
    """controllers / services 需要的通用事件接口。"""

    plugin: Any
    config: dict
    message_obj: Any
    message_str: str
    unified_msg_origin: str
    bot_uuid: str
    stopped: bool = False

    def plain_result(self, text: str) -> LangBotResult:
        return LangBotResult(text=str(text or ""))

    def chain_result(self, chain: list) -> LangBotResult:
        return LangBotResult(chain=list(chain or []))

    def stop_event(self) -> None:
        self.stopped = True

    async def send(self, result: LangBotResult | None) -> None:
        if result is None:
            return
        await self.send_result(result)

    async def send_result(self, result: LangBotResult | None) -> None:
        if result is None:
            return
        chain = (
            result.chain
            if result.chain is not None
            else [segments.Plain(result.text or "")]
        )
        await self.reply_chain(chain)

    async def reply_chain(self, chain: list) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def get_platform_name(self) -> str:
        return "langbot"

    def get_group_id(self) -> str:
        return ""

    def get_sender_id(self) -> str:
        return ""

    def get_sender_name(self) -> str:
        return ""

    def get_platform_id(self) -> str:
        return self.bot_uuid

    def is_admin(self) -> bool:
        return False


class LangBotEvent(_BaseEvent):
    """由 EventListener 的 *MessageReceived 事件构造的适配事件。"""

    def __init__(
        self,
        plugin,
        event_context,
        config: dict,
        *,
        bot_uuid: str,
        tmp_dir: str,
    ) -> None:
        self.plugin = plugin
        self.event_context = event_context
        self.config = config or {}
        self.bot_uuid = str(bot_uuid or "")
        self._tmp_files: list[str] = []
        self._image_trace_sent = False
        self._image_trace_defer_stop = False
        self._image_trace_record_blocks = None

        event = event_context.event
        self.raw_event = event
        # 部分 LangBot 版本/事件模型带 adapter_name（如 qqofficial-omni）；
        # 没有时回退为通用平台名 langbot
        self.adapter_name = str(getattr(event, "adapter_name", "") or "")
        self.launcher_type = str(getattr(event, "launcher_type", "") or "")
        self.launcher_id = str(getattr(event, "launcher_id", "") or "")
        self.sender_id = str(getattr(event, "sender_id", "") or "")
        message_event = getattr(event, "message_event", None)
        sender = getattr(message_event, "sender", None)

        converted = convert_inbound_chain(
            getattr(event, "message_chain", None),
            tmp_dir=tmp_dir,
            tracker=self._tmp_files,
        )
        self.message_str = "".join(
            seg.text for seg in converted if isinstance(seg, segments.Plain)
        )
        self.message_obj = SimpleNamespace(
            message=converted,
            message_id=self._message_id(event),
            sender=SimpleNamespace(
                card=self._member_card(sender),
                nickname=self._member_nickname(sender),
            ),
            raw_message=None,
            self_id=None,
        )
        self.unified_msg_origin = (
            f"langbot:{self.bot_uuid}:{self.launcher_type}_{self.launcher_id}"
        )
        self._sender = sender

    @staticmethod
    def _message_id(event) -> str:
        chain = getattr(event, "message_chain", None)
        try:
            value = chain.message_id
        except Exception:
            value = None
        return "" if value in (None, -1, "") else str(value)

    @staticmethod
    def _member_card(sender) -> str:
        if sender is None:
            return ""
        return str(getattr(sender, "member_name", "") or "")

    @staticmethod
    def _member_nickname(sender) -> str:
        if sender is None:
            return ""
        return str(
            getattr(sender, "member_name", "")
            or getattr(sender, "nickname", "")
            or getattr(sender, "remark", "")
            or ""
        )

    def get_platform_name(self) -> str:
        return self.adapter_name or "langbot"

    def get_group_id(self) -> str:
        return self.launcher_id if self.launcher_type == "group" else ""

    def get_sender_id(self) -> str:
        return self.sender_id

    def get_sender_name(self) -> str:
        return self._member_nickname(self._sender)

    def is_admin(self) -> bool:
        basic = self.config.get("basic") if isinstance(self.config, dict) else {}
        admin_ids = basic.get("admin_ids") if isinstance(basic, dict) else None
        if isinstance(admin_ids, str):
            admin_ids = [item.strip() for item in admin_ids.replace(",", "\n").splitlines()]
        if isinstance(admin_ids, (list, tuple)) and self.sender_id in {
            str(item).strip() for item in admin_ids if str(item).strip()
        }:
            return True
        if self.launcher_type == "group":
            permission = getattr(self._sender, "permission", None)
            role = getattr(permission, "value", permission)
            return str(role or "").upper() in {"ADMINISTRATOR", "OWNER"}
        return False

    async def reply_chain(self, chain: list) -> None:
        lb_chain = to_langbot_chain(chain)
        await self.event_context.reply(lb_chain)

    def cleanup(self) -> None:
        """清理本事件解析过程中产生的临时文件。"""
        for path in self._tmp_files:
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        self._tmp_files.clear()


class ToolEvent(_BaseEvent):
    """由 LangBot Tool 调用构造的事件（无 EventListener 上下文，回复当前查询）。"""

    def __init__(
        self,
        plugin,
        session,
        config: dict,
        *,
        bot_uuid: str,
        query_id: int = 0,
        tmp_dir: str,
    ) -> None:
        self.plugin = plugin
        self.config = config or {}
        self.bot_uuid = str(bot_uuid or "")
        self.query_id = int(query_id or 0)
        self.last_error = ""
        self._tmp_files: list[str] = []
        self._image_trace_sent = False
        self._image_trace_defer_stop = False
        self._image_trace_record_blocks = None

        launcher_type = getattr(session, "launcher_type", None)
        self.launcher_type = str(getattr(launcher_type, "value", launcher_type) or "person")
        self.launcher_id = str(getattr(session, "launcher_id", "") or "")
        self.sender_id = str(getattr(session, "sender_id", "") or "")
        self.message_str = ""
        self.message_obj = SimpleNamespace(
            message=[], message_id="", sender=SimpleNamespace(card="", nickname=""), raw_message=None
        )
        self.unified_msg_origin = (
            f"langbot:{self.bot_uuid}:{self.launcher_type}_{self.launcher_id}"
        )

    def get_group_id(self) -> str:
        return self.launcher_id if self.launcher_type == "group" else ""

    def get_sender_id(self) -> str:
        return self.sender_id

    async def reply_chain(self, chain: list) -> None:
        """通过事件上下文动作回复当前查询（无需 bot.message.send 能力）。"""
        lb_chain = to_langbot_chain(chain)
        try:
            await self.plugin.execution.invoke(
                "reply_message",
                query_id=self.query_id,
                message_chain=lb_chain.model_dump(mode="json"),
                quote_origin=False,
            )
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning(f"LangBot 回复当前查询失败: {exc}")

    def cleanup(self) -> None:
        for path in self._tmp_files:
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        self._tmp_files.clear()


__all__ = [
    "LangBotEvent",
    "LangBotResult",
    "ToolEvent",
    "bytes_mime",
    "convert_inbound_chain",
    "to_langbot_chain",
]
