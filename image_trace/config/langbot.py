"""LangBot 插件配置（扁平键）与内部配置（分组嵌套）互转。

LangBot 的 `spec.config` 是一层扁平字段列表，插件内部沿用原 AstrBot 版本的
分组布局（basic / delivery / image_bed / ...），由本模块把 `组名_字段名`
还原为嵌套 dict；JSON 对象字段（原面板的 dict 类型）以 JSON 文本传入。
"""

from __future__ import annotations

import json
from typing import Any

from ..log import logger

GROUPS: tuple[str, ...] = (
    "basic",
    "delivery",
    "image_bed",
    "storage_bucket",
    "random_media",
    "checkin",
    "vector_search",
    "limits",
)

# 以 JSON 文本承载的对象型配置项
JSON_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("image_bed", "extra_fields"),
        ("checkin", "quote_api_headers"),
    }
)

_SORTED_GROUPS = sorted(GROUPS, key=len, reverse=True)

DEFAULT_DATA_DIRNAME = ".langbot_plugin_image_trace"


def split_config_key(key: str) -> tuple[str, str]:
    """把 `组名_字段名` 拆成 (组, 字段)；未知前缀原样归入顶层。"""
    text = str(key or "")
    for group in _SORTED_GROUPS:
        prefix = f"{group}_"
        if text.startswith(prefix):
            return group, text[len(prefix) :]
    return "", text


def _parse_json_object(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if value is None or (isinstance(value, str) and not value.strip()):
        return {}
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:
            logger.warning("配置项不是合法 JSON，已按空对象处理")
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def build_nested_config(flat: dict[str, Any] | None) -> dict:
    """LangBot 扁平配置 → 内部分组配置 dict。"""
    nested: dict[str, dict] = {}
    for key, value in (flat or {}).items():
        group, field = split_config_key(str(key))
        if not group:
            continue
        if (group, field) in JSON_FIELDS:
            value = _parse_json_object(value)
        nested.setdefault(group, {})[field] = value
    return nested


def _basic_group(config: Any) -> dict:
    if not isinstance(config, dict):
        return {}
    group = config.get("basic")
    return group if isinstance(group, dict) else {}


def data_dir_from_config(config: dict) -> str:
    """解析插件数据目录：basic.data_dir 优先，留空用用户目录下的固定目录。"""
    import os

    raw = str(_basic_group(config).get("data_dir") or "").strip()
    if raw:
        return os.path.expanduser(raw)
    return os.path.join(os.path.expanduser("~"), DEFAULT_DATA_DIRNAME)


def command_prefix_from_config(config: dict) -> str:
    raw = _basic_group(config).get("command_prefix")
    prefix = str(raw if raw is not None else "/")
    return prefix.strip() or "/"


__all__ = [
    "DEFAULT_DATA_DIRNAME",
    "GROUPS",
    "JSON_FIELDS",
    "build_nested_config",
    "command_prefix_from_config",
    "data_dir_from_config",
    "split_config_key",
]
