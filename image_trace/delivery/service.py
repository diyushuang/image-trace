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
"""

from __future__ import annotations

import contextlib

from .. import segments as Comp
from ..image_delivery import (
    CompressionEvidence,
    SendOutcome,
    classify_send_error,
)
from ..log import logger

# 平台适配器抛出的明确失败文案（HTTP 4xx/5xx、上传失败等）；超时类不算明确失败
_PLATFORM_FAILURE_MARKERS = (
    "failed to upload media",
    "failed to send rich media",
    "failed to send private message",
    "failed to send group message",
    "failed to send",
    "http 4",
    "http 5",
    "bad request",
    "file size",
    "too large",
    "unsupported",
    "permission_denied",
    "permission denied",
)


def _is_definite_failure(exc: BaseException) -> bool:
    """判断异常是否代表「消息确定未送达」，只有这种情况才允许回退重试。"""
    if classify_send_error(exc) is SendOutcome.FAILED:
        return True
    text = str(exc).lower()
    if any(hint in text for hint in ("timeout", "timed out", "timedout", "time out", "超时")):
        return False
    return any(marker in text for marker in _PLATFORM_FAILURE_MARKERS)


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

    async def _try_send(self, host, event, chain: list, record_blocks: list[dict]) -> SendOutcome:
        """发送一条消息链并记账；返回三态结果。"""
        try:
            await event.reply_chain(chain)
        except Exception as exc:
            outcome = classify_send_error(exc)
            definite = _is_definite_failure(exc)
            if definite:
                logger.warning(f"图片回传明确失败: {type(exc).__name__}: {exc}")
                return SendOutcome.FAILED
            # 结果未知（超时等）：请求可能已送达，按已送达记账，绝不重发
            logger.warning(
                f"图片回传结果未知（按已送达处理、不重发）: {type(exc).__name__}: {exc}"
            )
            host._mark_event_sent(event)
            host._remember_sent_caption(event, self._chain_text(chain), record_blocks)
            return outcome
        host._mark_event_sent(event)
        host._remember_sent_caption(event, self._chain_text(chain), record_blocks)
        return SendOutcome.SENT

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
        """按配置选通道发送；只有明确失败才回退到另一条消息链。"""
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

            async def send_bytes_chain(*, include_text: bool) -> SendOutcome | None:
                """本地压缩字节链；准备失败返回 None（未尝试发送）。"""
                prepared = await host._prepare_delivery_blocks(image_blocks, compress=True)
                if prepared is None:
                    return None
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

            # 1) 直链模式：url / url-scaled（无本地图块时）/ native
            if mode in {"url", "url-scaled", "native"} and not (
                mode == "url-scaled" and has_path and allow_local_fallback
            ):
                plan = await ensure_url_plan()
                chain = self._build_url_chain(host, event, header, work_blocks, plan)
                outcome = await self._try_send(host, event, chain, record_blocks)
                if outcome is not SendOutcome.FAILED:
                    return
                if not allow_local_fallback:
                    return
                # 直链明确失败：改用本地压缩字节链（只发图片，避免重复配文）
                outcome = await send_bytes_chain(include_text=False)
                if outcome is not None and outcome is not SendOutcome.FAILED:
                    return
                return

            # 2) auto / bytes（以及 url-scaled 含本地图块）：本地压缩字节链
            if allow_local_fallback:
                outcome = await send_bytes_chain(include_text=True)
                if outcome is not None:
                    if outcome is not SendOutcome.FAILED:
                        return
                    # 字节链明确失败（常见于平台拒绝 base64/体积超限）：改发直链图片
                    logger.warning("本地压缩字节链发送失败，改用 URL 消息链兜底")
                    if any(block.get("url") for block in image_blocks):
                        plan = await ensure_url_plan()
                        chain = self._build_url_chain(
                            host, event, "", work_blocks, plan, include_text=False
                        )
                        outcome = await self._try_send(host, event, chain, record_blocks)
                        if outcome is not SendOutcome.FAILED:
                            return
                    return

            # 3) 最后兜底：URL 消息链（含配文；字节链未尝试时使用）
            if host._event_already_sent(event):
                return
            plan = await ensure_url_plan()
            chain = self._build_url_chain(host, event, header, work_blocks, plan)
            outcome = await self._try_send(host, event, chain, record_blocks)
            if outcome is SendOutcome.FAILED and allow_local_fallback:
                # URL 链明确失败（如平台拉不到图床直链）：再尝试本地压缩字节链
                await send_bytes_chain(include_text=False)
        finally:
            for owned in owned_paths:
                host._remove_quiet(owned)
