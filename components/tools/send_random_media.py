"""LLM 工具 sendRandomMedia：发送随机图片或视频到当前会话。"""

from __future__ import annotations

from typing import Any

from langbot_plugin.api.definition.components.tool.tool import Tool
from langbot_plugin.api.entities.builtin.provider import session as provider_session

from image_trace.adapter import ToolEvent
from image_trace.log import logger


class SendRandomMedia(Tool):
    async def call(
        self,
        params: dict[str, Any],
        session: provider_session.Session,
        query_id: int,
    ) -> str:
        plugin = self.plugin
        getter = getattr(plugin, "get_core", None)
        if callable(getter):
            core = await getter()
        else:
            core = getattr(plugin, "core", None)
        if core is None:
            return "图片溯源插件尚未初始化"
        bot_uuid = str(getattr(session, "bot_uuid", "") or "")
        if not bot_uuid:
            return "无法确定当前机器人，发送随机媒体失败"
        event = ToolEvent(
            plugin,
            session,
            core.config,
            bot_uuid=bot_uuid,
            query_id=query_id,
            tmp_dir=core.tmp_dir,
        )
        texts: list[str] = []
        try:
            directory = params.get("directory")
            content_type = params.get("content_type")
            async for result in core.controllers.random.send_random_media(
                event, directory, content_type
            ):
                if result.text:
                    texts.append(result.text)
                await event.send_result(result)
        except Exception as exc:
            logger.error(f"sendRandomMedia 执行失败: {exc}", exc_info=True)
            return f"发送随机媒体失败：{type(exc).__name__}"
        finally:
            event.cleanup()
        if event.last_error:
            return f"发送随机媒体失败：{event.last_error}"
        return "\n".join(texts) if texts else "已发送随机媒体"
