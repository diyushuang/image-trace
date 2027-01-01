"""插件统一日志入口：沿用 LangBot 插件进程的 root logging 配置。"""

from __future__ import annotations

import logging

logger = logging.getLogger("langbot_plugin_image_trace")
