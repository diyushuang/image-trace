"""共享 fixture：隔离数据目录与可配置的 ImageTraceCore 工厂。"""

from __future__ import annotations

import contextlib

import pytest

from image_trace import url_guard
from image_trace.core import ImageTraceCore


class _FakePlugin:
    """最小插件替身：只提供 core 需要的宿主属性。"""

    def __init__(self):
        self.core = None

    async def invoke_llm(self, **kwargs):  # pragma: no cover - 测试默认不启用 AI 复核
        raise RuntimeError("no llm in tests")

    async def send_message(self, **kwargs):  # pragma: no cover - 测试不主动发送
        return {"message_id": "test"}


@pytest.fixture
def data_dir(tmp_path):
    """把插件数据目录指向 tmp_path，隔离每个用例的库/临时文件。"""
    return tmp_path


@pytest.fixture
async def make_plugin(data_dir):
    """返回工厂 make_plugin(**config) -> ImageTraceCore；用例结束统一清理。"""
    created = []

    def factory(**overrides):
        plugin = _FakePlugin()
        core = ImageTraceCore(plugin, dict(overrides), str(data_dir))
        plugin.core = core
        created.append(core)
        return core

    yield factory
    for core in created:
        with contextlib.suppress(Exception):
            await core.terminate()
    url_guard.set_allowed_private_hosts(())
