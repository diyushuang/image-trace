"""LangBot 图片溯源插件入口。"""

from __future__ import annotations

import os

from langbot_plugin.api.definition.plugin import BasePlugin

from image_trace.config.langbot import build_nested_config, data_dir_from_config
from image_trace.core import ImageTraceCore
from image_trace.log import logger


class ImageTracePlugin(BasePlugin):
    """插件主类：读取 LangBot 扁平配置、初始化核心宿主门面。"""

    def __init__(self) -> None:
        super().__init__()
        self.core: ImageTraceCore | None = None

    async def initialize(self) -> None:
        flat = self.get_config() or {}
        config = build_nested_config(flat)
        data_dir = data_dir_from_config(config)
        os.makedirs(data_dir, exist_ok=True)
        self.core = ImageTraceCore(self, config, data_dir)
        await self.core.initialize()
        logger.info(
            f"图片溯源插件已初始化：数据目录={data_dir}，图库 {self.core.library.count()} 条"
        )

    async def on_installation_revoked(self, binding) -> None:
        # 专属运行进程退出时由系统回收；共享运行/停用时尽力落盘与释放资源
        core = getattr(self, "core", None)
        if core is not None:
            try:
                await core.terminate()
            except Exception as exc:  # pragma: no cover - 清理失败不影响卸载
                logger.warning(f"插件清理失败: {exc}")
            self.core = None
        return None
