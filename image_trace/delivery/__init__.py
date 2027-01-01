"""LangBot 投递层：统一走消息链发送，保留去重 / 压缩证据 / 临时文件清理不变量。"""

from .service import DeliveryService

__all__ = ["DeliveryService"]
