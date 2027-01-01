"""发送原语：本地压缩准备、URL 计划、压缩配文与 @ 前缀。

LangBot 适配后不再有 OneBot 原生直发，这里只保留与平台无关的字节级 /
消息段级能力，通过 host 门面调用配置读取、下载与探测。
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from ..common import COMPRESS_CONCURRENCY
from ..features import image_bytes_ok
from ..image_delivery import (
    CompressionEvidence,
    build_original_url,
    build_scaled_url,
    compression_evidence,
    is_public_http_url,
    is_scaling_needed,
    prepare_image_bytes,
    sniff_image_format,
)
from ..log import logger
from ..random_media import swap_url_origin

# 本地字节直传的安全上限：base64 编码后约 4.7MB，低于 QQ 官方 5MB 限制
MAX_LOCAL_SEND_BYTES = 3.5 * 1024 * 1024


def mention_prefix(host, event) -> list:
    """回传链开头的 @ 前缀；LangBot 统一不加 @，保持配文干净。"""
    return []


def public_media_url(host, url: str, settings: dict) -> str | None:
    """把图床直链换成「外部服务器下载得到」的公网地址；换不出来返回 None。

    QQ 官方等平台按 URL 上传时由腾讯服务器下载：内网直连（lan_base_url）只是
    图床与插件之间的便利通道，对外正源是 base_url，故命中内网主机时按
    base_url 换源（只换协议+主机端口，路径与查询串原样保留）。

    判定不能只看 IP 段：有些部署会把云厂商分配的公网段 IP 当作内网直连地址，
    句法检查会把它当公网地址放行。因此以配置为准：
    1. 命中内网直连主机（lan_base_url）→ 按 base_url 换回公网源；
    2. 换完仍落在内网主机上（说明 base_url 本身就配成了内网）→ 不可用；
    3. 与 base_url 同主机 → 视为公网直链（配置已声明它是公网站点）；
    4. 其余第三方主机 → 退化为句法判断（公网域名/公网 IP 放行）。
    """
    if not url:
        return None
    base = str(settings.get("base_url") or "").strip()
    lan_hosts = host._lan_url_hosts(settings)
    candidate = swap_url_origin(url, base, lan_hosts) if lan_hosts else url
    try:
        hostname = (urlsplit(candidate).hostname or "").lower()
    except ValueError:
        return None
    # 只与「内网地址的主机」比，不能与整个 _lan_url_hosts 比——后者里头还
    # 包含公网 base 的主机（换源后正是要落到它上面）
    lan_host = ""
    lan_base = str(settings.get("lan_base_url") or "").strip()
    if lan_base:
        try:
            lan_host = (urlsplit(lan_base).hostname or "").lower()
        except ValueError:
            lan_host = ""
    if lan_host and hostname == lan_host:
        # 换源后仍是内网主机：腾讯服务器访问不到，别发出一次必败的上传
        return None
    base_host = ""
    if base:
        try:
            base_host = (urlsplit(base).hostname or "").lower()
        except ValueError:
            base_host = ""
    if base_host and hostname == base_host:
        return candidate
    return candidate if is_public_http_url(candidate) else None


def mark_compressed_captions(host, blocks: list[dict], evidences: list[CompressionEvidence]) -> None:
    """为 mark_compressed 路径写入逐图配文。

    evidences 与 blocks 中的有图 block 一一对应（同序于 URL 直传计划或
    _prepare_delivery_blocks 的输出）；无图 block（例如没有可用直链的条目）
    按 UNKNOWN 处理，但它也要拿到配文，才不会在合并消息里消失。仅在
    mark_compressed 为真时调用，默认路径不触碰 block["text"]。
    """
    index = 0
    for block in blocks:
        if block.get("url") or block.get("path"):
            evidence = evidences[index]
            index += 1
        else:
            evidence = CompressionEvidence.UNKNOWN
        block["text"] = host._vector_caption(block, evidence)


async def prepare_delivery_blocks(
    host,
    blocks: list[dict],
    *,
    compress: bool,
    delivery_config,
    encode_options,
) -> list[tuple[bytes, bool]] | None:
    """准备要发送的字节，逐图压缩在并发上限内并行执行。

    顺序必须与传入的 image_blocks 一致（调用方按下标取用），因此用
    gather 收集结果而不是 as_completed。任一张失败即整体返回 None，
    调用方据此改走 URL 链——与逐张串行时的语义一致。
    """
    mode, max_side, quality = delivery_config
    target_bytes, use_webp = encode_options
    # 未配置目标体积时也设一个安全上限：1MB 静态图上传更快，降低 QQ 官方等
    # 平台富媒体上传超时（850027）的概率
    if not target_bytes:
        target_bytes = 1 * 1024 * 1024
    semaphore = asyncio.Semaphore(COMPRESS_CONCURRENCY)

    async def prepare_one(block: dict) -> tuple[bytes, bool] | None:
        async with semaphore:
            data = await host._load_delivery_bytes(block, validate=not compress)
            if data is None:
                return None
            if not compress or mode == "native":
                # native 是「原样交给适配器」（如已合成好的签到卡片）；url 模式的
                # 字节链只在直链失败时兜底，仍要压缩/转码（HEIF 等原样发会被
                # QQ 官方以 850019 拒收）
                return data, False
            result = await asyncio.to_thread(
                prepare_image_bytes,
                data,
                max_side,
                quality,
                target_bytes=target_bytes,
                use_webp=use_webp,
            )
            if result is not None:
                if len(result[0]) > MAX_LOCAL_SEND_BYTES and block.get("url"):
                    logger.warning(
                        f"图片压缩后仍有 {len(result[0]) / 1024 / 1024:.1f}MB，超过本地直传安全上限，改用 URL 发送"
                    )
                    return None
                return result
            if await asyncio.to_thread(image_bytes_ok, data):
                # 压缩失败但图片本身可用（格式不支持重编码等）：回退原字节
                logger.warning(
                    f"图片本地压缩失败，回退原字节: 格式={sniff_image_format(data) or '未知'}, "
                    f"大小={len(data) / 1024:.0f}KB"
                )
                return data, False
            if sniff_image_format(data) == "AVIF":
                logger.warning(
                    "AVIF 图片当前环境无法解码（Pillow 版本过低），改用 URL 发送: "
                    f"大小={len(data) / 1024:.0f}KB；升级 Pillow>=11.3 可启用 AVIF 本地压缩"
                )
                return None
            logger.warning(
                f"回退图片无法解码，改用 URL 发送: 格式={sniff_image_format(data) or '未知'}, "
                f"大小={len(data) / 1024:.0f}KB"
            )
            return None

    prepared = await asyncio.gather(
        *(prepare_one(block) for block in blocks if block.get("url") or block.get("path"))
    )
    if any(item is None for item in prepared):
        return None
    return list(prepared)


async def url_delivery_plan(
    host,
    image_blocks: list[dict],
    max_side: int,
    mode: str,
    *,
    quality: int = 85,
    scaled_url_style: str = "query",
    verify_scaled: bool = False,
) -> tuple[list[str], list[CompressionEvidence]]:
    """决定每张图 URL 直传实际发哪个 URL，并给出压缩证据，两者同序对应。

    只有最长边确实超过 max_side（或尺寸未知）时才追加图床缩放参数——不超过
    max_side 的图，图床按 fallback=original 原样返回，追加参数只是白白触发
    一次处理。开启 verify_scaled 时进一步实测缩放版是否真的更小，这也是
    「已压缩」文案唯一的一手依据；实测不出来就按 UNKNOWN 处理。
    """
    urls: list[str] = []
    sizes: list[tuple] = []
    jobs: list[tuple[str, str, int] | None] = []
    verify = (
        mode == "url-scaled" and verify_scaled and not host._scaled_verify_cooling()
    )
    for block in image_blocks:
        original = build_original_url(str(block.get("url") or ""))
        size = (block.get("width"), block.get("height"))
        sizes.append(size)
        if mode != "url-scaled" or not original:
            urls.append(original or str(block.get("url") or ""))
            jobs.append(None)
            continue
        scaled = build_scaled_url(original, max_side, quality=quality, style=scaled_url_style)
        if is_scaling_needed(size, max_side) is False or scaled == original:
            urls.append(original)
            jobs.append(None)
            continue
        urls.append(scaled)
        jobs.append((original, scaled, host._known_bytes(block)) if verify else None)

    verified = await host._verify_scaled_batch(jobs) if any(jobs) else {}
    evidences = [
        compression_evidence(sizes[index], max_side, verified_smaller=verified.get(index))
        for index in range(len(image_blocks))
    ]
    return urls, evidences
