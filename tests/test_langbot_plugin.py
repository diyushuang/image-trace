"""LangBot 适配层、指令路由、投递服务与端到端流程测试。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import os
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from langbot_plugin.api.entities import events
from langbot_plugin.api.entities.builtin.platform import message as lb_message
from PIL import Image as PILImage

from image_trace import segments
from image_trace.adapter import (
    LangBotEvent,
    ToolEvent,
    convert_inbound_chain,
    to_langbot_chain,
)
from image_trace.config.langbot import (
    build_nested_config,
    command_prefix_from_config,
    data_dir_from_config,
)
from image_trace.core import ImageTraceCore
from image_trace.delivery import DeliveryService
from image_trace.delivery.primitives import public_media_url
from image_trace.image_delivery import CompressionEvidence, DeliveryTarget
from image_trace.router import dispatch, parse_command


def make_png(color=(200, 30, 30), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def data_url(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


class FakeEventContext:
    def __init__(self, chain, *, launcher_type="group", sender_id="20002", role="ADMINISTRATOR"):
        self.replies = []
        self.prevented = False
        self.event = SimpleNamespace(
            message_chain=chain,
            launcher_type=launcher_type,
            launcher_id="10001" if launcher_type == "group" else sender_id,
            sender_id=sender_id,
            message_event=SimpleNamespace(
                sender=SimpleNamespace(
                    member_name="tester",
                    nickname="tester",
                    permission=SimpleNamespace(value=role),
                )
            ),
        )

    async def reply(self, chain, quote_origin=False):
        self.replies.append(chain)
        return {}

    async def get_bot_uuid(self):
        return "bot-uuid-1"

    def prevent_default(self):
        self.prevented = True


class FakePlugin:
    def __init__(self):
        self.core = None
        self.sent_messages = []
        self.execution = SimpleNamespace(invoke=self._invoke)

    async def _invoke(self, operation_id, **kwargs):
        self.sent_messages.append({"operation_id": operation_id, **kwargs})
        return {}

    async def send_message(self, **kwargs):
        self.sent_messages.append({"send_message": True, **kwargs})
        return {"message_id": "sent-1"}


# ----------------------------------------------------------------------
# 配置转换
# ----------------------------------------------------------------------


def test_build_nested_config_maps_groups_and_json_fields():
    nested = build_nested_config(
        {
            "basic_search_engine": "hash",
            "basic_scan_dirs": ["/a", "/b"],
            "image_bed_extra_fields": '{"album": "x"}',
            "checkin_quote_api_headers": "bad-json",
            "delivery_napcat_mode": "url",
            "unknown_key": 1,
        }
    )
    assert nested["basic"]["search_engine"] == "hash"
    assert nested["basic"]["scan_dirs"] == ["/a", "/b"]
    assert nested["image_bed"]["extra_fields"] == {"album": "x"}
    assert nested["checkin"]["quote_api_headers"] == {}
    assert nested["delivery"]["napcat_mode"] == "url"
    assert "unknown_key" not in nested


def test_data_dir_and_prefix_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    default_dir = data_dir_from_config(build_nested_config({}))
    assert default_dir.endswith(".langbot_plugin_image_trace")
    assert data_dir_from_config(build_nested_config({"basic_data_dir": str(tmp_path / "d")})) == str(
        tmp_path / "d"
    )
    assert command_prefix_from_config(build_nested_config({})) == "/"
    assert command_prefix_from_config(build_nested_config({"basic_command_prefix": "!"})) == "!"


# ----------------------------------------------------------------------
# 路由解析
# ----------------------------------------------------------------------


def test_parse_command_aliases_and_prefix():
    assert parse_command("/溯源", "/") == ("溯源", "")
    assert parse_command("/找原图 风景", "/") == ("溯源", "风景")
    assert parse_command("/原图修复", "/") == ("原图修复", "")
    assert parse_command("/原图", "/") == ("原图", "")
    assert parse_command("/溯源@bot", "/") == ("溯源", "")
    assert parse_command("!随机图 风景", "!") == ("随机图", "风景")
    assert parse_command("hello", "/") is None
    assert parse_command("/", "/") is None


@pytest.mark.asyncio
async def test_router_admin_gate_and_delete_argument(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    plugin.core = core

    # 非管理员：被拒，不进入控制器
    ctx = FakeEventContext(lb_message.MessageChain([lb_message.Plain(text="/溯源删除 1")]), role="MEMBER")
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
    await dispatch(core, event, "溯源删除", "1")
    assert "仅管理员" in str(ctx.replies[-1])
    event.cleanup()

    # 管理员 + 非法编号：用法提示
    ctx = FakeEventContext(lb_message.MessageChain([lb_message.Plain(text="/溯源删除 abc")]))
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
    await dispatch(core, event, "溯源删除", "abc")
    assert "用法" in str(ctx.replies[-1])
    event.cleanup()

    # admin_ids 配置对私聊生效
    core.config.setdefault("basic", {})["admin_ids"] = ["20002"]
    ctx = FakeEventContext(
        lb_message.MessageChain([lb_message.Plain(text="/溯源状态")]),
        launcher_type="person",
        role="MEMBER",
    )
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
    assert event.is_admin() is True
    event.cleanup()
    await core.terminate()


# ----------------------------------------------------------------------
# 消息段与事件适配
# ----------------------------------------------------------------------


def test_inbound_chain_converts_plain_image_quote_and_file(tmp_path):
    png = make_png()
    tracker: list[str] = []
    chain = lb_message.MessageChain(
        [
            lb_message.Plain(text="/溯源 "),
            lb_message.Image(url="https://example.com/a.png", base64=data_url(png)),
            lb_message.Quote(
                id="42",
                sender_id="u1",
                origin=lb_message.MessageChain(
                    [lb_message.Plain(text="🖼️ 原图"), lb_message.Image(url="https://example.com/b.png")]
                ),
            ),
            lb_message.File(name="a.csv", url="https://example.com/a.csv"),
        ]
    )
    converted = convert_inbound_chain(chain, tmp_dir=str(tmp_path), tracker=tracker)
    assert isinstance(converted[0], segments.Plain)
    image = converted[1]
    assert isinstance(image, segments.Image)
    path = asyncio.run(image.convert_to_file_path())
    assert os.path.isfile(path)
    assert path in tracker
    reply = converted[2]
    assert isinstance(reply, segments.Reply)
    assert reply.id == "42"
    assert reply.message_str == "🖼️ 原图"
    assert isinstance(reply.chain[1], segments.Image)
    file_seg = converted[3]
    assert isinstance(file_seg, segments.File)
    assert asyncio.run(file_seg.get_file()) == "https://example.com/a.csv"


def test_outbound_chain_text_first_then_images_and_local_path_as_base64(tmp_path):
    png = make_png()
    local = tmp_path / "card.png"
    local.write_bytes(png)
    chain = [
        segments.Plain("标题"),
        segments.Image.fromURL("https://example.com/a.png"),
        segments.Image.fromFileSystem(str(local)),
        segments.Video.fromURL("https://example.com/v.mp4"),
        segments.File(name="f.txt", url="https://example.com/f.txt"),
    ]
    lb_chain = to_langbot_chain(chain)
    types = [type(c).__name__ for c in lb_chain.root]
    assert types == ["Plain", "Image", "Image", "File", "File"]
    assert lb_chain.root[1].url == "https://example.com/a.png"
    assert lb_chain.root[2].base64.startswith("data:image/png;base64,")
    assert lb_chain.root[3].name == "v.mp4"
    assert lb_chain.root[3].url == "https://example.com/v.mp4"
    assert lb_chain.root[4].url == "https://example.com/f.txt"


def test_langbot_event_fields_and_cleanup(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    png = make_png()
    ctx = FakeEventContext(
        lb_message.MessageChain(
            [
                lb_message.Image(base64=data_url(png)),
                lb_message.Plain(text="/登记原图 备注"),
            ]
        )
    )
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b1", tmp_dir=core.tmp_dir)
    assert event.message_str == "/登记原图 备注"
    assert event.get_group_id() == "10001"
    assert event.get_sender_id() == "20002"
    assert event.get_sender_name() == "tester"
    assert event.is_admin() is True
    assert event.unified_msg_origin == "langbot:b1:group_10001"
    assert len(event.message_obj.message) == 2
    # 解析产生的临时文件在 cleanup 后删除
    img = event.message_obj.message[0]
    path = asyncio.run(img.convert_to_file_path())
    assert os.path.isfile(path)
    event.cleanup()
    assert not os.path.exists(path)
    asyncio.run(core.terminate())


@pytest.mark.asyncio
async def test_tool_event_sends_to_session_target(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    session = SimpleNamespace(
        launcher_type=SimpleNamespace(value="group"),
        launcher_id="8888",
        sender_id="7777",
        bot_uuid="bot-1",
    )
    event = ToolEvent(
        plugin, session, core.config, bot_uuid="bot-1", query_id=123, tmp_dir=core.tmp_dir
    )
    await event.send_result(event.plain_result("hello"))
    assert plugin.sent_messages
    sent = plugin.sent_messages[0]
    assert sent["operation_id"] == "reply_message"
    assert sent["query_id"] == 123
    assert sent["quote_origin"] is False
    assert sent["message_chain"][0]["text"] == "hello"
    await core.terminate()


# ----------------------------------------------------------------------
# 投递服务不变量
# ----------------------------------------------------------------------


class FakeDeliveryHost:
    def __init__(
        self,
        tmp_path,
        *,
        prepared=None,
        offbox=False,
        flip_offbox_on_hint=False,
        load_fails=False,
    ):
        self.tmp_dir = str(tmp_path)
        self.prepared = prepared
        self.remembered = []
        self.captions = []
        self.removed = []
        self.delivery_config = ("auto", 1920, 85, "query")
        self._scaled_cooling = False
        self.offbox = offbox
        self.flip_offbox_on_hint = flip_offbox_on_hint
        self.qq_hint = False
        self.private_urls: set[str] = set()
        self.load_fails = load_fails
        self.prepare_calls = 0

    def _event_already_sent(self, event):
        return bool(getattr(event, "_image_trace_sent", False))

    def _delivery_target(self, event):
        return DeliveryTarget(
            name="qqofficial-omni" if self.offbox else "langbot",
            direct_send=False,
            offbox_upload=self.offbox,
            native_mention=False,
        )

    def _mark_qq_official_hint(self):
        self.qq_hint = True
        if self.flip_offbox_on_hint:
            self.offbox = True

    def _random_settings(self):
        return {"base_url": "https://img.example.com", "lan_base_url": ""}

    def _public_media_url(self, url, settings):
        if not url or any(marker in url for marker in self.private_urls):
            return None
        return url

    def _remember_blocks(self, event, blocks):
        self.remembered.append(blocks)

    def _remember_sent_caption(self, event, caption, blocks):
        self.captions.append((caption, blocks))

    def _mark_event_sent(self, event):
        event._image_trace_sent = True

    def _mention_prefix(self, event):
        return []

    def _remove_quiet(self, path):
        self.removed.append(path)
        with contextlib.suppress(OSError):
            os.remove(path)

    def _delivery_config(self):
        return self.delivery_config

    async def _url_delivery_plan(self, image_blocks, max_side, mode, *, quality=85, scaled_url_style="query"):
        urls = []
        evidences = []
        for block in image_blocks:
            urls.append(str(block.get("url") or ""))
            evidences.append(CompressionEvidence.ORIGINAL)
        return urls, evidences

    async def _prepare_delivery_blocks(self, image_blocks, *, compress):
        self.prepare_calls += 1
        if self.prepared is None:
            return None
        return list(self.prepared)

    async def _load_delivery_bytes(self, block, *, validate=False):
        if self.load_fails:
            return None
        return make_png((40, 160, 80), (320, 240))

    def _mark_compressed_captions(self, blocks, evidences):
        for block, evidence in zip(blocks, evidences, strict=False):
            if evidence is CompressionEvidence.COMPRESSED:
                block["text"] = "已压缩"
            else:
                block["text"] = "原图"


class FakeDeliveryEvent:
    def __init__(self, *, fail_times=0, fail_exc=None):
        self.replies = []
        self.fail_times = fail_times
        self.fail_exc = fail_exc or TimeoutError("timeout")
        self._image_trace_sent = False

    async def reply_chain(self, chain):
        self.replies.append(chain)
        if len(self.replies) <= self.fail_times:
            raise self.fail_exc


class ActionFailed(Exception):
    """模拟协议端明确失败（类名命中 classify_send_error 的明确失败表）。"""


@pytest.mark.asyncio
async def test_delivery_auto_sends_once_and_remembers_caption(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent()
    service = DeliveryService(host, host._delivery_config)
    blocks = [{"url": "https://example.com/a.png", "file_name": "a.png"}]
    await service.deliver(event, "标题", blocks)
    assert len(event.replies) == 1
    chain = event.replies[0]
    assert isinstance(chain[0], segments.Plain)
    assert isinstance(chain[-1], segments.Image)
    assert chain[0].text == "标题"
    assert event._image_trace_sent is True
    assert host.captions and host.captions[0][0] == "标题"
    # 同一事件第二次投递被去重
    await service.deliver(event, "标题2", blocks)
    assert len(event.replies) == 1


@pytest.mark.asyncio
async def test_delivery_unknown_error_does_not_resend(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent(fail_times=99, fail_exc=TimeoutError("timeout"))
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 1
    assert event._image_trace_sent is True
    assert host.captions


@pytest.mark.asyncio
async def test_delivery_definite_failure_falls_back_to_url_chain(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent(fail_times=1, fail_exc=ActionFailed("send failed"))
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    first, second = event.replies
    assert isinstance(first[-1], segments.Image) and first[-1].data
    assert isinstance(second[-1], segments.Image) and second[-1].url == "https://example.com/a.png"


@pytest.mark.asyncio
async def test_delivery_compressed_caption_only_with_evidence(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), True)])
    event = FakeDeliveryEvent()
    service = DeliveryService(host, host._delivery_config)
    blocks = [{"url": "https://example.com/a.png", "file_name": "a.png"}]
    await service.deliver(event, "标题", blocks, mark_compressed=True)
    assert "已压缩" in event.replies[0][0].text
    # 调用方原始块不被改写（本批使用副本）
    assert "text" not in blocks[0]


@pytest.mark.asyncio
async def test_delivery_platform_http_error_falls_back_to_image_only_url_chain(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError("Failed to send rich media message: HTTP 400 bad request"),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    first, second = event.replies
    assert isinstance(first[0], segments.Plain)
    assert isinstance(first[-1], segments.Image) and first[-1].data
    # 回退链只补发图片，避免配文重复
    assert len(second) == 1
    assert isinstance(second[0], segments.Image) and second[0].url == "https://example.com/a.png"


@pytest.mark.asyncio
async def test_delivery_qq_upload_timeout_retries_with_small_image(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError(
            'Failed to upload media: HTTP 400 {"message":"富媒体文件上传超时",'
            '"code":850027,"err_code":40034003}'
        ),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    first, second = event.replies
    assert isinstance(first[0], segments.Plain)
    assert isinstance(first[-1], segments.Image) and first[-1].data
    # 上传超时兜底：只补发小图，不重复配文
    assert len(second) == 1
    assert isinstance(second[0], segments.Image) and second[0].data
    from image_trace.image_delivery import sniff_image_format

    assert sniff_image_format(second[0].data) == "JPEG"


@pytest.mark.asyncio
async def test_delivery_url_mode_failure_falls_back_to_local_bytes(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    host.delivery_config = ("url", 1920, 85, "query")
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError("Failed to upload media: HTTP 400 bad request"),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    second = event.replies[1]
    assert len(second) == 1
    assert isinstance(second[0], segments.Image) and second[0].data


@pytest.mark.asyncio
async def test_delivery_cleans_owned_temp_files(tmp_path):
    tmp_file = tmp_path / "owned.jpg"
    tmp_file.write_bytes(make_png())
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    event = FakeDeliveryEvent()
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(
        event,
        "标题",
        [{"path": str(tmp_file), "_tmp_owned": True}],
    )
    assert str(tmp_file) in host.removed
    assert not tmp_file.exists()


@pytest.mark.asyncio
async def test_delivery_offbox_auto_prefers_public_url(tmp_path):
    # QQ 官方等媒体转存平台：auto 且有公网直链时优先 URL 上传，不再先传 base64
    host = FakeDeliveryHost(tmp_path, prepared=None, offbox=True)
    event = FakeDeliveryEvent()
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://img.example.com/file/a.jpg"}])
    assert len(event.replies) == 1
    chain = event.replies[0]
    assert isinstance(chain[0], segments.Plain)
    assert isinstance(chain[-1], segments.Image)
    assert chain[-1].url == "https://img.example.com/file/a.jpg"
    assert not chain[-1].data


@pytest.mark.asyncio
async def test_delivery_offbox_without_public_url_uses_bytes(tmp_path):
    # 直链不是公网可达（内网/私有）：不走必败的 URL 上传，直接本地字节链
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)], offbox=True)
    host.private_urls.add("img.internal")
    event = FakeDeliveryEvent()
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "http://img.internal/file/a.jpg"}])
    assert len(event.replies) == 1
    chain = event.replies[0]
    assert isinstance(chain[-1], segments.Image) and chain[-1].data


@pytest.mark.asyncio
async def test_delivery_offbox_url_failure_falls_back_to_bytes_chain(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)], offbox=True)
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError(
            'Failed to upload media: HTTP 400 {"message":"下载原始文件失败",'
            '"code":850026,"err_code":40034001}'
        ),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://img.example.com/file/a.jpg"}])
    assert len(event.replies) == 2
    first, second = event.replies
    assert isinstance(first[-1], segments.Image) and first[-1].url
    # 回退链只补发图片（文字已在首条消息发出）
    assert len(second) == 1
    assert isinstance(second[0], segments.Image) and second[0].data


@pytest.mark.asyncio
async def test_delivery_qq_timeout_hint_switches_to_url_fallback(tmp_path):
    # 未识别平台时先走字节链；850027 报错置位 QQ 官方特征后，回退优先公网直链
    host = FakeDeliveryHost(
        tmp_path, prepared=[(make_png(), False)], flip_offbox_on_hint=True
    )
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError(
            'Failed to upload media: HTTP 400 {"message":"富媒体文件上传超时",'
            '"code":850027,"err_code":40034003}'
        ),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://img.example.com/file/a.jpg"}])
    assert host.qq_hint is True
    assert len(event.replies) == 2
    first, second = event.replies
    assert isinstance(first[-1], segments.Image) and first[-1].data
    assert len(second) == 1
    assert isinstance(second[0], segments.Image)
    assert second[0].url == "https://img.example.com/file/a.jpg"


@pytest.mark.asyncio
async def test_delivery_format_unsupported_850019_converts_to_small_jpeg(tmp_path):
    # QQ 官方 850019（如 HEIF 伪装成 .jpeg）：跳过原样字节链，直接转静态 JPEG 重试
    host = FakeDeliveryHost(tmp_path, prepared=[(make_png(), False)])
    host.delivery_config = ("url", 1920, 85, "query")
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError(
            'Failed to upload media: HTTP 400 {"message":"富媒体文件格式不支持",'
            '"code":850019,"err_code":40034002}'
        ),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    assert host.prepare_calls == 0
    second = event.replies[1]
    assert len(second) == 1
    assert isinstance(second[0], segments.Image) and second[0].data
    from image_trace.image_delivery import sniff_image_format

    assert sniff_image_format(second[0].data) == "JPEG"


@pytest.mark.asyncio
async def test_delivery_format_unsupported_failure_notice(tmp_path):
    host = FakeDeliveryHost(tmp_path, prepared=None, load_fails=True)
    host.delivery_config = ("url", 1920, 85, "query")
    event = FakeDeliveryEvent(
        fail_times=1,
        fail_exc=RuntimeError(
            'Failed to upload media: HTTP 400 {"message":"富媒体文件格式不支持",'
            '"code":850019,"err_code":40034002}'
        ),
    )
    service = DeliveryService(host, host._delivery_config)
    await service.deliver(event, "标题", [{"url": "https://example.com/a.png"}])
    assert len(event.replies) == 2
    assert "不支持该图片格式" in event.replies[1][0].text


@pytest.mark.asyncio
async def test_prepare_delivery_blocks_compresses_in_url_mode(tmp_path):
    # url 模式的字节链是直链失败后的兜底，仍要压缩/转码（不能原样回传 HEIF 等）
    from image_trace.delivery.primitives import prepare_delivery_blocks
    from image_trace.image_delivery import sniff_image_format

    noise = PILImage.effect_noise((400, 400), 120).convert("RGB")
    buf = io.BytesIO()
    noise.save(buf, format="PNG")
    big_png = buf.getvalue()
    assert len(big_png) > 200 * 1024

    class Host:
        async def _load_delivery_bytes(self, block, *, validate=True):
            return big_png

    result = await prepare_delivery_blocks(
        Host(),
        [{"url": "https://example.com/big.png"}],
        compress=True,
        delivery_config=("url", 1920, 85),
        encode_options=(0, False),
    )
    assert result is not None
    data, compressed = result[0]
    assert compressed is True
    assert sniff_image_format(data) == "JPEG"


def test_public_media_url_swaps_lan_origin_and_rejects_private(tmp_path):
    class Host:
        @staticmethod
        def _lan_url_hosts(settings):
            hosts = [urlsplit(settings["lan_base_url"]).hostname]
            base_host = urlsplit(settings["base_url"]).hostname
            if base_host:
                hosts.append(base_host)
            return tuple(h for h in hosts if h)

    settings = {
        "base_url": "https://img.example.com",
        "lan_base_url": "http://img.lan:8080",
    }
    host = Host()
    # 内网直连地址按 base_url 换回公网源
    assert (
        public_media_url(host, "http://img.lan:8080/file/a.jpg?x=1", settings)
        == "https://img.example.com/file/a.jpg?x=1"
    )
    # 公网 base 主机本身视为可达
    assert (
        public_media_url(host, "https://img.example.com/file/a.jpg", settings)
        == "https://img.example.com/file/a.jpg"
    )
    # 第三方公网直链原样放行
    assert (
        public_media_url(host, "https://cdn.example.org/a.jpg", settings)
        == "https://cdn.example.org/a.jpg"
    )
    # 私有地址/内网短名换不出公网源
    assert public_media_url(host, "http://192.168.1.5/a.jpg", settings) is None
    assert public_media_url(host, "http://imgbed/a.jpg", settings) is None
    # base_url 本身是内网时视为不可用
    lan_only = {
        "base_url": "http://img.lan:8080",
        "lan_base_url": "http://img.lan:8080",
    }
    assert public_media_url(host, "http://img.lan:8080/file/a.jpg", lan_only) is None
    assert public_media_url(host, "", settings) is None


def test_langbot_event_adapter_name_detects_qqofficial(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    ctx = FakeEventContext(lb_message.MessageChain([lb_message.Plain(text="/随机图")]))
    ctx.event.adapter_name = "qqofficial-omni"
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b1", tmp_dir=core.tmp_dir)
    assert event.get_platform_name() == "qqofficial-omni"
    assert core._delivery_target(event).offbox_upload is True
    event.cleanup()
    asyncio.run(core.terminate())


def test_core_mark_qq_official_hint_flips_delivery_target(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    ctx = FakeEventContext(lb_message.MessageChain([lb_message.Plain(text="/随机图")]))
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b1", tmp_dir=core.tmp_dir)
    assert core._delivery_target(event).offbox_upload is False
    core._mark_qq_official_hint()
    assert core._delivery_target(event).offbox_upload is True
    event.cleanup()
    asyncio.run(core.terminate())


# ----------------------------------------------------------------------
# 端到端：登记原图 → 溯源
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_then_trace_flow(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    plugin.core = core
    await core.initialize()
    png = make_png()

    # 1) 登记原图
    ctx = FakeEventContext(
        lb_message.MessageChain(
            [lb_message.Image(base64=data_url(png)), lb_message.Plain(text="/登记原图 测试原图")]
        )
    )
    event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
    parsed = parse_command(event.message_str, "/")
    ctx.prevent_default()
    await dispatch(core, event, *parsed)
    assert ctx.prevented is True
    assert core.library.count() == 1
    assert "已登记原图 #1" in str(ctx.replies[-1])
    event.cleanup()

    # 2) 溯源命中并回传图片
    ctx2 = FakeEventContext(
        lb_message.MessageChain(
            [lb_message.Image(base64=data_url(png)), lb_message.Plain(text="/溯源")]
        )
    )
    event2 = LangBotEvent(plugin, ctx2, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
    parsed2 = parse_command(event2.message_str, "/")
    await dispatch(core, event2, *parsed2)
    assert len(ctx2.replies) == 1
    chain = ctx2.replies[0]
    assert "哈希比对成功" in str(chain)
    assert any(isinstance(comp, lb_message.Image) for comp in chain)
    event2.cleanup()
    await core.terminate()


@pytest.mark.asyncio
async def test_event_listener_component_dispatches_and_prevents_default(tmp_path):
    from components.event_listener.default import ImageTraceEventListener

    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    plugin.core = core
    listener = ImageTraceEventListener()
    listener.plugin = plugin
    await listener.initialize()

    png = make_png()
    ctx = FakeEventContext(
        lb_message.MessageChain(
            [lb_message.Image(base64=data_url(png)), lb_message.Plain(text="/登记原图 监听器")]
        )
    )
    handler = listener.registered_handlers[events.GroupMessageReceived][0]
    await handler(ctx)
    assert ctx.prevented is True
    assert "已登记原图 #1" in str(ctx.replies[-1])
    await core.terminate()


def test_random_settings_falls_back_to_image_bed_base(tmp_path):
    plugin = FakePlugin()
    core = ImageTraceCore(
        plugin,
        build_nested_config(
            {
                "image_bed_mode": "cloudflare_imgbed",
                "image_bed_cfi_base_url": "https://img.example.com/",
            }
        ),
        str(tmp_path),
    )
    assert core._random_settings()["base_url"] == "https://img.example.com"


@pytest.mark.asyncio
async def test_random_image_command_sends_image_chain(tmp_path):
    from aiohttp import web

    png = make_png((10, 120, 200), (96, 96))
    port_holder = {}

    async def handle_random(request):
        return web.json_response({"url": f"http://127.0.0.1:{port_holder['port']}/file/a.png"})

    async def handle_file(request):
        return web.Response(body=png, content_type="image/png")

    app = web.Application()
    app.router.add_get("/random", handle_random)
    app.router.add_get("/file/a.png", handle_file)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    port_holder["port"] = port
    base = f"http://127.0.0.1:{port}"
    try:
        plugin = FakePlugin()
        core = ImageTraceCore(
            plugin,
            build_nested_config(
                {
                    "random_media_base_url": base,
                    "random_media_lan_base_url": base,
                    "random_media_send_thumbnail": False,
                    "random_media_retry_count": 0,
                    "delivery_napcat_mode": "auto",
                }
            ),
            str(tmp_path),
        )
        plugin.core = core
        await core.initialize()
        ctx = FakeEventContext(
            lb_message.MessageChain([lb_message.Plain(text="/随机图")]),
            launcher_type="person",
            sender_id="20002",
            role="MEMBER",
        )
        event = LangBotEvent(plugin, ctx, core.config, bot_uuid="b", tmp_dir=core.tmp_dir)
        parsed = parse_command(event.message_str, "/")
        assert parsed == ("随机图", "")
        ctx.prevent_default()
        await dispatch(core, event, *parsed)
        assert len(ctx.replies) == 1
        chain = ctx.replies[0]
        assert any(isinstance(comp, lb_message.Plain) for comp in chain.root)
        images = [comp for comp in chain.root if isinstance(comp, lb_message.Image)]
        assert len(images) == 1
        assert images[0].base64.startswith("data:image/")
        event.cleanup()
        await core.terminate()
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_plugin_rebuilds_core_when_config_appears_later(tmp_path, monkeypatch):
    from main import ImageTracePlugin

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    class LateConfigPlugin(ImageTracePlugin):
        def __init__(self):
            super().__init__()
            self.flat = {}

        def get_config(self):
            return dict(self.flat)

    plugin = LateConfigPlugin()
    plugin.flat = {}
    await plugin.initialize()
    first = plugin.core
    assert first is not None
    assert first.config == {}
    plugin.flat = {"basic_data_dir": str(tmp_path), "basic_search_engine": "hash"}
    second = await plugin.get_core()
    assert second is not first
    assert second.config["basic"]["search_engine"] == "hash"
    await second.terminate()


@pytest.mark.asyncio
async def test_tool_component_sends_random_media_result(tmp_path):
    from components.tools.send_random_media import SendRandomMedia

    plugin = FakePlugin()
    core = ImageTraceCore(plugin, build_nested_config({}), str(tmp_path))
    plugin.core = core
    tool = SendRandomMedia()
    tool.plugin = plugin
    session = SimpleNamespace(
        launcher_type=SimpleNamespace(value="person"),
        launcher_id="9001",
        sender_id="9001",
        bot_uuid="bot-9",
    )

    async def fake_send(event, directory=None, content_type=None):
        yield event.plain_result("随机图已发送")

    core.controllers.random.send_random_media = fake_send
    result = await tool.call({"directory": "风景"}, session, 42)
    assert result == "随机图已发送"
    assert plugin.sent_messages
    assert plugin.sent_messages[0]["operation_id"] == "reply_message"
    assert plugin.sent_messages[0]["query_id"] == 42
    await core.terminate()
