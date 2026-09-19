"""app/security/crypto.py — 敏感数据加密工具。

用于加密 models.json 里的 API Key 等敏感信息。
加密密钥从环境变量 SA_SECURITY__ENCRYPTION_KEY 读取。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.fernet import Fernet

logger = logging.getLogger(__name__)

# 加密标记前缀，用于判断是否已加密
_ENCRYPTED_PREFIX = "enc::"


def _get_encryption_key() -> Optional[bytes]:
    """获取加密密钥。

    优先从环境变量 SA_SECURITY__ENCRYPTION_KEY 读取。
    如果没配置，返回 None（表示不加密，兼容开发环境）。
    """
    key = os.getenv("SA_SECURITY__ENCRYPTION_KEY", "").strip()
    if not key:
        return None

    # 如果用户提供的是字符串，转成 32 字节密钥
    if len(key) < 32:
        # 不够长的话，用 SHA256 生成 32 字节密钥
        key_bytes = hashlib.sha256(key.encode()).digest()
    else:
        key_bytes = key.encode()[:32]

    # 转成 Fernet 需要的 urlsafe base64 格式
    return base64.urlsafe_b64encode(key_bytes)


def encrypt_value(plaintext: str) -> str:
    """加密敏感值。

    如果没配置加密密钥，返回原文（兼容开发环境）。
    """
    if not plaintext:
        return plaintext

    key = _get_encryption_key()
    if not key:
        return plaintext

    try:
        f = Fernet(key)
        encrypted = f.encrypt(plaintext.encode())
        return _ENCRYPTED_PREFIX + encrypted.decode()
    except Exception as e:
        logger.warning("加密失败，返回原文: %s", e)
        return plaintext


def decrypt_value(ciphertext: str) -> str:
    """解密敏感值。

    如果没有加密标记，直接返回原文（兼容未加密的数据）。
    """
    if not ciphertext:
        return ciphertext

    if not ciphertext.startswith(_ENCRYPTED_PREFIX):
        return ciphertext

    key = _get_encryption_key()
    if not key:
        logger.warning("值已加密但未配置解密密钥")
        return ciphertext

    try:
        f = Fernet(key)
        encrypted_data = ciphertext[len(_ENCRYPTED_PREFIX):].encode()
        decrypted = f.decrypt(encrypted_data)
        return decrypted.decode()
    except Exception as e:
        logger.warning("解密失败，返回原文: %s", e)
        return ciphertext


def is_encrypted(value: str) -> bool:
    """判断值是否已加密。"""
    return value.startswith(_ENCRYPTED_PREFIX) if value else False


def generate_key() -> str:
    """生成一个新的加密密钥（用于初始化）。"""
    return Fernet.generate_key().decode()
