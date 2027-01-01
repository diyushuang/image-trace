"""指令路由：解析 LangBot 消息文本中的命令并分发到 controllers。

LangBot 的 Command 组件上下文不携带消息链（拿不到同条消息/引用里的图片），
因此本插件在 `*MessageReceived` 事件监听器里自行匹配命令并 `prevent_default()`，
等价于原 AstrBot 版本的 `@filter.command` 注册。
"""

from __future__ import annotations

from .config.langbot import command_prefix_from_config
from .log import logger

# 规范命令 → (控制器属性, 方法名, 是否需要管理员)
COMMANDS: dict[str, tuple[str, str, bool]] = {
    "溯源": ("trace", "trace", False),
    "登记原图": ("register", "register_image", False),
    "原图": ("original", "original_image", False),
    "原图修复": ("original", "original_repair", False),
    "随机图": ("random", "random_image", False),
    "随机视频": ("random", "random_video", False),
    "签到": ("checkin", "checkin", False),
    "签到文案导入": ("checkin", "checkin_import", False),
    "溯源状态": ("trace", "status", False),
    "溯源昵称": ("admin", "nickname_diag", True),
    "溯源重扫": ("admin", "rescan", True),
    "溯源删除": ("admin", "delete_entry", True),
    "溯源帮助": ("trace", "trace_help", False),
}

ALIASES: dict[str, str] = {
    "找原图": "溯源",
    "原图登记": "登记原图",
    "随机图片": "随机图",
    "打卡": "签到",
    "签到文案上传": "签到文案导入",
}


def parse_command(text: str, prefix: str) -> tuple[str, str] | None:
    """从消息文本解析 (规范命令名, 参数文本)；不是本插件命令返回 None。"""
    raw = str(text or "").strip()
    prefix = prefix or "/"
    if not raw.startswith(prefix):
        return None
    body = raw[len(prefix) :].strip()
    if not body:
        return None
    parts = body.split(None, 1)
    token = parts[0]
    # 群里可能带 @机器人 后缀：/溯源@bot
    if "@" in token:
        token = token.split("@", 1)[0]
    canonical = ALIASES.get(token, token)
    if canonical not in COMMANDS:
        return None
    return canonical, parts[1] if len(parts) > 1 else ""


async def _send_results(event, generator) -> None:
    async for result in generator:
        await event.send_result(result)


async def dispatch(core, event, command: str, args: str) -> None:
    """执行一条已识别的插件命令。"""
    controller_name, method_name, admin_only = COMMANDS[command]
    if admin_only and not event.is_admin():
        await event.send_result(event.plain_result("⛔ 仅管理员可使用该指令。"))
        return
    controller = getattr(core.controllers, controller_name)
    handler = getattr(controller, method_name)
    try:
        if command == "溯源删除":
            raw_id = args.strip().split()[0] if args.strip() else ""
            try:
                entry_id = int(raw_id.lstrip("#"))
            except ValueError:
                await event.send_result(
                    event.plain_result("用法：/溯源删除 <编号>（编号可在 /溯源状态 或登记回执中查看）")
                )
                return
            await _send_results(event, handler(event, entry_id))
            return
        await _send_results(event, handler(event))
    except Exception as exc:
        logger.error(f"指令 /{command} 执行失败: {exc}", exc_info=True)
        await event.send_result(
            event.plain_result("⚠️ 指令执行失败，详情请查看机器人日志。")
        )


async def handle_message(core, event) -> bool:
    """处理一条入站消息；返回是否命中本插件命令。"""
    prefix = command_prefix_from_config(core.config)
    parsed = parse_command(event.message_str, prefix)
    if parsed is None:
        return False
    command, args = parsed
    await dispatch(core, event, command, args)
    return True


__all__ = ["ALIASES", "COMMANDS", "dispatch", "handle_message", "parse_command"]
