"""app/infra/crypto.py — 敏感配置加解密辅助（兼容 models.json 既有 enc:: 密文）。"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.fernet import Fernet

logger = logging.getLogger(__name__)

_ENCRYPTED_PREFIX = "enc::"


def _get_encryption_key() -> Optional[bytes]:
    key = os.getenv("SA_SECURITY__ENCRYPTION_KEY", "").strip()
    if not key:
        return None
    key_bytes = hashlib.sha256(key.encode()).digest() if len(key) < 32 else key.encode()[:32]
    return base64.urlsafe_b64encode(key_bytes)


def encrypt_value(plaintext: str) -> str:
    if not plaintext:
        return plaintext
    key = _get_encryption_key()
    if not key:
        return plaintext
    try:
        return _ENCRYPTED_PREFIX + Fernet(key).encrypt(plaintext.encode()).decode()
    except Exception as exc:
        logger.warning("加密失败，返回原文: %s", exc)
        return plaintext


def decrypt_value(ciphertext: str) -> str:
    if not ciphertext or not ciphertext.startswith(_ENCRYPTED_PREFIX):
        return ciphertext
    key = _get_encryption_key()
    if not key:
        logger.warning("值已加密但未配置解密密钥")
        return ciphertext
    try:
        return Fernet(key).decrypt(ciphertext[len(_ENCRYPTED_PREFIX):].encode()).decode()
    except Exception as exc:
        logger.warning("解密失败，返回原文: %s", exc)
        return ciphertext
