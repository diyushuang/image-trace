"""投递编排服务（LangBot 版）：去重 → 计划 → 发送 → 记账。

五条发送不变量保持与原实现一致：

1. 同一事件只投递一次；超时等结果未知按已送达处理，绝不重发；
2. 只有明确失败（`SendOutcome.FAILED` 或平台明确报错）才允许回退；
3. 「已压缩」配文只按实测证据写入；
4. 临时文件无论成功 / 失败 / 生成器关闭都在 ``finally`` 清理；
5. 发送结果回执 / 配文入账，供 `/原图` 精确回查。

与 AstrBot 版的差异：LangBot 统一通过消息链发送（`event.reply_chain`），
不再有 OneBot 原生直发与 QQ 官方上传接管通道；通道配置中的
`auto` / `bytes` 走本地压缩字节链，`url` / `url-scaled` / `native` 走直链链。

QQ 官方机器人（媒体经腾讯服务器转存）常见两类明确失败：
- `HTTP 400 850027 富媒体文件上传超时`（发送数据超时，建议稍后重试）：错误文案
  里带「超时」二字，不能被误判为结果未知；有公网直链时优先 URL 上传（请求体
  极小、腾讯侧下载转存），否则依次尝试小图重压与直链兜底。
- `HTTP 400 850019 富媒体文件格式不支持`（如 HEIF/动图等）：原样 URL/字节发送
  都会被拒，直接转静态 JPEG（1024px / q70 / 400KB，动图取首帧）重试。
"""

from __future__ import annotations

import asyncio
import contextlib

from .. import segments as Comp
from ..image_delivery import (
    CompressionEvidence,
    SendOutcome,
    build_scaled_url,
    classify_send_error,
    prepare_upload_safe_bytes,
)
from ..log import logger

# 平台适配器返回的明确失败（HTTP 4xx/5xx、上传被拒等）
_HTTP_FAILURE_MARKERS = (
    "failed to upload media",
    "failed to send rich media",
    "failed to send private message",
    "failed to send group message",
    "failed to send",
    "http 4",
    "http 5",
    "bad request",
    "40034003",
    "850027",
    "上传超时",
)
_OTHER_FAILURE_MARKERS = (
    "file size",
    "too large",
    "unsupported",
    "permission_denied",
    "permission denied",
)
# 客户端侧超时（结果未知，不能重发）
_CLIENT_TIMEOUT_MARKERS = (
    "timed out",
    "timedout",
    "time out",
    "read timeout",
    "connect timeout",
    "connecttimeout",
    "readtimeout",
    "超时",
)
_UPLOAD_TIMEOUT_MARKERS = (
    "850027",
    "40034003",
    "上传超时",
    "upload timeout",
)
# 平台明确表示不支持该图片格式（QQ 官方 850019 / err_code 40034002）
_FORMAT_UNSUPPORTED_MARKERS = (
    "850019",
    "40034002",
    "格式不支持",
    "unsupported format",
    "unsupported image format",
)
# LangBot 的 QQ 官方富媒体接口独有报错文案（qq_official_api/api.py）
_QQ_OFFICIAL_ERROR_MARKERS = (
    "failed to upload media",
    "failed to send rich media",
)


def _is_definite_failure(exc: BaseException) -> bool:
    """判断异常是否代表「消息确定未送达」，只有这种情况才允许回退重试。

    注意顺序：平台 HTTP 报错（如 `Failed to upload media: HTTP 400 ... 上传超时`）
    虽然文案含「超时」，但平台已明确返回 4xx，属于确定失败；只有客户端侧超时
    （TimeoutError / "timed out" 且没有 HTTP 状态）才按结果未知处理。
    """
    if classify_send_error(exc) is SendOutcome.FAILED:
        return True
    text = str(exc).lower()
    if any(marker in text for marker in _HTTP_FAILURE_MARKERS):
        return True
    if any(marker in text for marker in _OTHER_FAILURE_MARKERS):
        return True
    if any(hint in text for hint in _CLIENT_TIMEOUT_MARKERS):
        return False
    return False


def _is_upload_timeout(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _UPLOAD_TIMEOUT_MARKERS)


def _is_format_unsupported(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _FORMAT_UNSUPPORTED_MARKERS)


def _is_qq_official_error(exc: BaseException | None) -> bool:
    """异常是否来自 LangBot 的 QQ 官方富媒体接口（文案为该适配器独有）。"""
    if exc is None:
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _QQ_OFFICIAL_ERROR_MARKERS)


class DeliveryService:
    """统一回传编排；host 为插件核心门面（ImageTraceCore）。"""

    def __init__(self, host, delivery_config) -> None:
        self.host = host
        self.delivery_config = delivery_config

    @staticmethod
    def _chain_text(chain: list) -> str:
        """消息链里实际发出的纯文本（配文回查键）。"""
        return "\n".join(
            str(seg.text) for seg in chain if isinstance(seg, Comp.Plain) and seg.text
        )

    @staticmethod
    def _offbox_public_urls(host, image_blocks: list[dict]) -> list[str | None]:
        """逐图换算出外部平台能下载到的公网直链；换不出来的位置为 None。"""
        settings = host._random_settings()
        return [
            host._public_media_url(str(block.get("url") or ""), settings)
            if block.get("url")
            else None
            for block in image_blocks
        ]

    def _build_url_chain(
        self,
        host,
        event,
        header: str,
        blocks: list[dict],
        url_plan: tuple[list[str], list],
        *,
        include_text: bool = True,
    ) -> list:
        """URL 直链消息链：全部文字集中在前，图片连续排在末尾。"""
        urls, _evidences = url_plan
        chain = host._mention_prefix(event)
        if include_text:
            texts: list[str] = []
            if header:
                texts.append(header)
            for block in blocks:
                text = str(block.get("text") or "").strip()
                if text:
                    texts.append(text)
            if texts:
                chain.append(Comp.Plain("\n".join(texts)))
        image_index = 0
        for block in blocks:
            path = str(block.get("path") or "")
            if block.get("url"):
                chain.append(Comp.Image.fromURL(urls[image_index]))
            elif path:
                chain.append(Comp.Image.fromFileSystem(path))
            if block.get("url") or path:
                image_index += 1
        return chain

    def _build_bytes_chain(
        self,
        host,
        event,
        header: str,
        blocks: list[dict],
        prepared: list[tuple[bytes, bool]],
        *,
        include_text: bool = True,
    ) -> list:
        """本地压缩字节链：文字集中在前，图片连续排在末尾。"""
        chain = host._mention_prefix(event)
        if include_text:
            texts: list[str] = []
            if header:
                texts.append(header)
            for block in blocks:
                text = str(block.get("text") or "").strip()
                if text:
                    texts.append(text)
            if texts:
                chain.append(Comp.Plain("\n".join(texts)))
        image_index = 0
        for block in blocks:
            if block.get("url") or block.get("path"):
                data, _compressed = prepared[image_index]
                chain.append(Comp.Image.fromBytes(data))
                image_index += 1
        return chain

    async def _try_send(
        self, host, event, chain: list, record_blocks: list[dict]
    ) -> tuple[SendOutcome, Exception | None]:
        """发送一条消息链并记账；返回 (三态结果, 异常)。"""
        try:
            await event.reply_chain(chain)
        except Exception as exc:
            if _is_qq_official_error(exc):
                with contextlib.suppress(Exception):
                    host._mark_qq_official_hint()
            if _is_definite_failure(exc):
                logger.warning(f"图片回传明确失败: {type(exc).__name__}: {exc}")
                return SendOutcome.FAILED, exc
            # 结果未知（超时等）：请求可能已送达，按已送达记账，绝不重发
            logger.warning(
                f"图片回传结果未知（按已送达处理、不重发）: {type(exc).__name__}: {exc}"
            )
            host._mark_event_sent(event)
            host._remember_sent_caption(event, self._chain_text(chain), record_blocks)
            return classify_send_error(exc), exc
        host._mark_event_sent(event)
        host._remember_sent_caption(event, self._chain_text(chain), record_blocks)
        return SendOutcome.SENT, None

    async def _notify_failure(self, event, exc: Exception | None) -> None:
        """所有兜底都失败后补一条简短失败提示（不重复配文，只报原因）。"""
        if _is_format_unsupported(exc):
            text = "⚠️ 图片发送失败：平台不支持该图片格式，自动转 JPEG 重试仍未成功，请稍后再试"
        elif _is_upload_timeout(exc):
            text = "⚠️ 图片发送失败：平台富媒体上传超时，已自动压缩重试仍未成功，请稍后再试"
        else:
            text = "⚠️ 图片发送失败：平台拒绝了图片消息，请查看机器人日志"
        try:
            await event.reply_chain([Comp.Plain(text)])
        except Exception as notify_exc:
            logger.debug(f"发送失败提示也未成功: {notify_exc}")

    async def deliver(
        self,
        event,
        header: str,
        blocks: list[dict],
        *,
        mode_override: str | None = None,
        allow_local_fallback: bool = True,
        mark_compressed: bool = False,
        remember_blocks: list[dict] | None = None,
    ) -> None:
        """按配置选通道发送；只有明确失败才回退到另一条消息链。

        QQ 官方（媒体经腾讯服务器转存）特殊处理：该平台 URL 上传只需一次极小
        的 JSON 请求，由腾讯侧下载转存；二进制直传则把 base64 塞进请求体，体
        积大或链路慢时容易返回 850027「富媒体文件上传超时」。因此识别为 QQ
        官方后（事件带 adapter_name，或观测到其独有上传报错后置位），auto 模
        式在拿到公网直链时优先 URL 上传，失败再依次回退本地字节链与小图重压。
        """
        host = self.host
        if host._event_already_sent(event):
            logger.warning("本次事件已投递过图片，跳过重复投递")
            return

        record_blocks = blocks if remember_blocks is None else remember_blocks
        host._remember_blocks(event, record_blocks)
        with contextlib.suppress(Exception):
            event._image_trace_record_blocks = record_blocks

        # 不改调用方传入的块：mark_compressed 会写 block["text"]，复制一份本批使用
        work_blocks = [dict(block) for block in blocks]
        owned_paths = [
            str(block.get("path") or "")
            for block in work_blocks
            if block.get("_tmp_owned") and block.get("path")
        ]
        try:
            mode, max_side, quality, scaled_url_style = self.delivery_config()
            if mode_override is not None:
                mode = mode_override
            image_blocks = [
                block for block in work_blocks if block.get("url") or block.get("path")
            ]
            url_plan: tuple[list[str], list] | None = None
            has_path = any(block.get("path") for block in image_blocks)
            prepared_normal: list[tuple[bytes, bool]] | None = None
            prepared_normal_loaded = False
            prepared_small: list[tuple[bytes, bool]] | None = None
            prepared_small_loaded = False
            offbox_public: list[str | None] | None = None
            offbox_public_loaded = False

            def is_offbox() -> bool:
                """是否媒体经第三方服务器转存的平台（动态读取，含刚置位的特征）。"""
                return bool(host._delivery_target(event).offbox_upload)

            def get_offbox_public() -> list[str | None]:
                nonlocal offbox_public, offbox_public_loaded
                if not offbox_public_loaded:
                    offbox_public = self._offbox_public_urls(host, image_blocks)
                    offbox_public_loaded = True
                return offbox_public

            def offbox_url_ready() -> bool:
                """QQ 官方 URL 上传前确认每张图都拿得到公网直链。"""
                if not is_offbox():
                    return False
                if not image_blocks:
                    return True
                return all(get_offbox_public())

            async def ensure_url_plan():
                nonlocal url_plan
                if url_plan is None:
                    url_plan = await host._url_delivery_plan(
                        image_blocks,
                        max_side,
                        mode,
                        quality=quality,
                        scaled_url_style=scaled_url_style,
                    )
                    if mark_compressed:
                        host._mark_compressed_captions(work_blocks, url_plan[1])
                return url_plan

            async def get_normal_prepared():
                nonlocal prepared_normal, prepared_normal_loaded
                if not prepared_normal_loaded:
                    prepared_normal = await host._prepare_delivery_blocks(
                        image_blocks, compress=True
                    )
                    prepared_normal_loaded = True
                return prepared_normal

            async def get_small_prepared():
                """小图重压兜底：1024px / q70 / 400KB，动图取首帧转静态 JPEG。"""
                nonlocal prepared_small, prepared_small_loaded
                if prepared_small_loaded:
                    return prepared_small
                prepared_small_loaded = True
                result: list[tuple[bytes, bool]] = []
                try:
                    for block in image_blocks:
                        data = await host._load_delivery_bytes(block, validate=False)
                        if data is None:
                            return None
                        small = await asyncio.to_thread(
                            prepare_upload_safe_bytes,
                            data,
                            1024,
                            70,
                            target_bytes=400 * 1024,
                        )
                        if small is None:
                            return None
                        result.append(small)
                except Exception as exc:
                    logger.debug(f"小图重压准备失败: {exc}")
                    return None
                prepared_small = result
                return prepared_small

            async def send_bytes_chain(
                *, include_text: bool
            ) -> tuple[SendOutcome | None, Exception | None]:
                """本地压缩字节链；准备失败返回 (None, None)（未尝试发送）。"""
                prepared = await get_normal_prepared()
                if prepared is None:
                    return None, None
                evidences = [
                    CompressionEvidence.COMPRESSED
                    if compressed
                    else CompressionEvidence.ORIGINAL
                    for _data, compressed in prepared
                ]
                final_header = header
                if mark_compressed:
                    host._mark_compressed_captions(work_blocks, evidences)
                elif any(item is CompressionEvidence.COMPRESSED for item in evidences):
                    final_header = f"{header}（已压缩）"
                chain = self._build_bytes_chain(
                    host,
                    event,
                    final_header,
                    work_blocks,
                    prepared,
                    include_text=include_text,
                )
                return await self._try_send(host, event, chain, record_blocks)

            async def send_small_bytes_chain() -> tuple[SendOutcome | None, Exception | None]:
                """小图重压兜底链（只发图片）；明确失败时短延迟重试一次。"""
                prepared = await get_small_prepared()
                if prepared is None:
                    return None, None
                chain = self._build_bytes_chain(
                    host,
                    event,
                    "",
                    work_blocks,
                    prepared,
                    include_text=False,
                )
                outcome, exc = await self._try_send(host, event, chain, record_blocks)
                if outcome is SendOutcome.FAILED:
                    # 明确失败说明图片未送达，短暂等待后重试一次是安全的
                    await asyncio.sleep(0.8)
                    outcome, exc = await self._try_send(host, event, chain, record_blocks)
                return outcome, exc

            async def send_url_chain(
                *, include_text: bool, require_public: bool = False
            ) -> tuple[SendOutcome | None, Exception | None]:
                """URL 直链消息链；require_public 且缺公网直链时返回 (None, None)。"""
                plan = await ensure_url_plan()
                urls, evidences = plan
                if require_public and is_offbox():
                    public = get_offbox_public()
                    if not public or not all(public):
                        return None, None
                    if mode == "url-scaled":
                        urls = [
                            build_scaled_url(
                                url,
                                max_side,
                                quality=quality,
                                style=scaled_url_style,
                            )
                            for url in public
                        ]
                    else:
                        urls = list(public)
                    plan = (urls, evidences)
                chain = self._build_url_chain(
                    host,
                    event,
                    header if include_text else "",
                    work_blocks,
                    plan,
                    include_text=include_text,
                )
                return await self._try_send(host, event, chain, record_blocks)

            # 1) 直链模式：url / url-scaled / native
            if mode in {"url", "url-scaled", "native"} and not (
                mode == "url-scaled" and has_path and allow_local_fallback
            ):
                outcome, exc = await send_url_chain(
                    include_text=True, require_public=allow_local_fallback
                )
                if outcome is None:
                    # offbox 且没有可用公网直链：URL 上传必败，文字也还没发，
                    # 直接改走带配文的本地压缩字节链
                    if not allow_local_fallback:
                        await self._notify_failure(event, exc)
                        return
                    outcome, exc = await send_bytes_chain(include_text=True)
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    outcome, exc2 = await send_small_bytes_chain()
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    await self._notify_failure(event, exc2 or exc)
                    return
                if outcome is not SendOutcome.FAILED:
                    return
                if not allow_local_fallback:
                    await self._notify_failure(event, exc)
                    return
                if _is_format_unsupported(exc):
                    # 平台不支持该图片格式（QQ 官方 850019，如 HEIF/动图）：字节链
                    # 原样发送同样会被拒，直接转静态 JPEG 重试
                    outcome, exc3 = await send_small_bytes_chain()
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    await self._notify_failure(event, exc3 or exc)
                    return
                outcome, exc2 = await send_bytes_chain(include_text=False)
                if outcome is not None and outcome is not SendOutcome.FAILED:
                    return
                outcome, exc3 = await send_small_bytes_chain()
                if outcome is not None and outcome is not SendOutcome.FAILED:
                    return
                await self._notify_failure(event, exc3 or exc2 or exc)
                return

            # 2) auto / bytes（以及 url-scaled 含本地图块）
            if allow_local_fallback:
                # QQ 官方 auto：有公网直链就优先 URL 上传（请求极小、腾讯侧下载），
                # 失败再回退本地压缩字节链与小图重压
                if mode == "auto" and offbox_url_ready():
                    outcome, exc = await send_url_chain(
                        include_text=True, require_public=True
                    )
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    if _is_format_unsupported(exc):
                        outcome, exc3 = await send_small_bytes_chain()
                        if outcome is not None and outcome is not SendOutcome.FAILED:
                            return
                        await self._notify_failure(event, exc3 or exc)
                        return
                    outcome, exc2 = await send_bytes_chain(include_text=False)
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    outcome, exc3 = await send_small_bytes_chain()
                    if outcome is not None and outcome is not SendOutcome.FAILED:
                        return
                    await self._notify_failure(event, exc3 or exc2 or exc)
                    return

                outcome, exc = await send_bytes_chain(include_text=True)
                if outcome is not None:
                    if outcome is not SendOutcome.FAILED:
                        return
                    # 平台不支持该图片格式（QQ 官方 850019）：原样字节与直链都会被
                    # 拒，直接转静态 JPEG 重试
                    if _is_format_unsupported(exc):
                        outcome2, exc2 = await send_small_bytes_chain()
                        if outcome2 is not None and outcome2 is not SendOutcome.FAILED:
                            return
                        await self._notify_failure(event, exc2 or exc)
                        return
                    # 字节链明确失败：QQ 官方上传超时（850027）时请求体越小越容易
                    # 过——先试一次公网直链（若可用），再小图重压；其它失败先换直链。
                    if _is_upload_timeout(exc):
                        if offbox_url_ready():
                            outcome_url, exc_url = await send_url_chain(
                                include_text=False, require_public=True
                            )
                            if (
                                outcome_url is not None
                                and outcome_url is not SendOutcome.FAILED
                            ):
                                return
                            exc = exc_url or exc
                        outcome2, exc2 = await send_small_bytes_chain()
                        if outcome2 is not None and outcome2 is not SendOutcome.FAILED:
                            return
                        await self._notify_failure(event, exc2 or exc)
                        return
                    if any(block.get("url") for block in image_blocks) and (
                        not is_offbox() or offbox_url_ready()
                    ):
                        outcome2, exc2 = await send_url_chain(
                            include_text=False, require_public=is_offbox()
                        )
                        if outcome2 is not None and outcome2 is not SendOutcome.FAILED:
                            return
                        outcome3, exc3 = await send_small_bytes_chain()
                        if outcome3 is not None and outcome3 is not SendOutcome.FAILED:
                            return
                        await self._notify_failure(event, exc3 or exc2 or exc)
                        return
                    outcome3, exc3 = await send_small_bytes_chain()
                    if outcome3 is not None and outcome3 is not SendOutcome.FAILED:
                        return
                    await self._notify_failure(event, exc3 or exc)
                    return

            # 3) 最后兜底：URL 消息链（含配文；字节链未尝试时使用）
            if host._event_already_sent(event):
                return
            outcome, exc = await send_url_chain(
                include_text=True, require_public=is_offbox() and allow_local_fallback
            )
            if outcome is None:
                await self._notify_failure(event, exc)
                return
            if outcome is SendOutcome.FAILED and allow_local_fallback:
                # URL 链明确失败（如平台拉不到图床直链）：再尝试本地压缩字节链
                if _is_format_unsupported(exc):
                    outcome3, exc3 = await send_small_bytes_chain()
                    if outcome3 is not None and outcome3 is not SendOutcome.FAILED:
                        return
                    await self._notify_failure(event, exc3 or exc)
                    return
                outcome2, exc2 = await send_bytes_chain(include_text=False)
                if outcome2 is not None and outcome2 is not SendOutcome.FAILED:
                    return
                outcome3, exc3 = await send_small_bytes_chain()
                if outcome3 is not None and outcome3 is not SendOutcome.FAILED:
                    return
                await self._notify_failure(event, exc3 or exc2 or exc)
            elif outcome is SendOutcome.FAILED:
                await self._notify_failure(event, exc)
        finally:
            for owned in owned_paths:
                host._remove_quiet(owned)
