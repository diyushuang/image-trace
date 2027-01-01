"""消息监听器：在 *MessageReceived 阶段识别并执行插件指令。"""

from __future__ import annotations

from langbot_plugin.api.definition.components.common.event_listener import EventListener
from langbot_plugin.api.entities import context, events

from image_trace.adapter import LangBotEvent
from image_trace.config.langbot import command_prefix_from_config
from image_trace.log import logger
from image_trace.router import dispatch, parse_command


class ImageTraceEventListener(EventListener):
    async def initialize(self) -> None:
        await super().initialize()

        @self.handler(events.PersonMessageReceived)
        @self.handler(events.GroupMessageReceived)
        async def on_message(event_context: context.EventContext):
            plugin = self.plugin
            core = None
            try:
                getter = getattr(plugin, "get_core", None)
                if callable(getter):
                    core = await getter()
                else:
                    core = getattr(plugin, "core", None)
            except Exception as exc:
                logger.error(f"初始化插件核心失败: {exc}", exc_info=True)
                return
            if core is None:
                return
            event = None
            try:
                bot_uuid = await event_context.get_bot_uuid()
                event = LangBotEvent(
                    plugin,
                    event_context,
                    core.config,
                    bot_uuid=bot_uuid,
                    tmp_dir=core.tmp_dir,
                )
                parsed = parse_command(
                    event.message_str, command_prefix_from_config(core.config)
                )
                if parsed is None:
                    return
                # 命中插件指令：拦截后续默认流程（AI 聊天 / 内置命令 / 其他处理器）
                event_context.prevent_default()
                await dispatch(core, event, parsed[0], parsed[1])
            except Exception as exc:
                logger.error(f"处理消息失败: {exc}", exc_info=True)
            finally:
                if event is not None:
                    event.cleanup()
