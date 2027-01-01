"""LangBot 图片溯源插件入口。"""

from __future__ import annotations

import asyncio
import json
import os

from langbot_plugin.api.definition.plugin import BasePlugin

from image_trace.config.langbot import build_nested_config, data_dir_from_config
from image_trace.core import ImageTraceCore
from image_trace.log import logger


class ImageTracePlugin(BasePlugin):
    """插件主类：读取 LangBot 扁平配置、初始化核心宿主门面。

    配置在每次调用时按需校验：部分 LangBot/Plugin Runtime 版本在
    ``initialize()`` 阶段读取不到安装配置，首次消息/工具调用时再构建核心，
    避免插件以空配置运行（表现为 /随机图 等依赖配置的指令全部失败）。
    """

    def __init__(self) -> None:
        super().__init__()
        self.core: ImageTraceCore | None = None
        self._config_fingerprint = ""
        self._core_lock = asyncio.Lock()

    async def _ensure_core(self) -> ImageTraceCore:
        flat = self.get_config() or {}
        fingerprint = json.dumps(flat, sort_keys=True, ensure_ascii=False, default=str)
        async with self._core_lock:
            if self.core is not None and fingerprint == self._config_fingerprint:
                return self.core
            previous = self.core
            if previous is not None:
                try:
                    await previous.terminate()
                except Exception as exc:  # pragma: no cover - 清理失败不阻塞重建
                    logger.warning(f"旧核心清理失败: {exc}")
            config = build_nested_config(flat)
            data_dir = data_dir_from_config(config)
            os.makedirs(data_dir, exist_ok=True)
            core = ImageTraceCore(self, config, data_dir)
            await core.initialize()
            self.core = core
            self._config_fingerprint = fingerprint
            logger.info(
                f"图片溯源插件核心已就绪：数据目录={data_dir}，配置项={len(flat)}，"
                f"图库 {core.library.count()} 条"
            )
            return core

    async def initialize(self) -> None:
        await self._ensure_core()

    async def get_core(self) -> ImageTraceCore:
        """供组件在每次调用前获取最新配置对应的核心实例。"""
        return await self._ensure_core()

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
