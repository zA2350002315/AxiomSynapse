"""app/security/content_security.py — 内容安全。

提供 PII 检测、敏感词过滤、有害内容检测。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


@dataclass
class SecurityCheckResult:
    """安全检查结果。"""
    passed: bool
    issues: List[Dict[str, Any]] = field(default_factory=list)
    pii_detected: List[str] = field(default_factory=list)
    sensitive_words: List[str] = field(default_factory=list)
    risk_level: str = "low"  # low/medium/high

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "issues": self.issues,
            "pii_detected": self.pii_detected,
            "sensitive_words": self.sensitive_words,
            "risk_level": self.risk_level,
        }


class PIIDetector:
    """PII（个人身份信息）检测器。"""

    # 常见 PII 正则模式
    PATTERNS = {
        "email": r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b',
        "phone_cn": r'\b1[3-9]\d{9}\b',
        "phone_us": r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b',
        "id_card_cn": r'\b[1-9]\d{5}(18|19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dXx]\b',
        "credit_card": r'\b(?:\d[ -]*?){13,16}\b',
        "ssn_us": r'\b\d{3}-\d{2}-\d{4}\b',
        "ipv4": r'\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b',
        "url": r'https?://[^\s<>"]+|www\.[^\s<>"]+',
    }

    def __init__(self, enabled_patterns: Optional[List[str]] = None):
        """初始化 PII 检测器。

        Args:
            enabled_patterns: 启用的检测模式（None=全部启用）
        """
        self.enabled_patterns = enabled_patterns or list(self.PATTERNS.keys())
        self._compiled = {
            name: re.compile(pattern, re.IGNORECASE)
            for name, pattern in self.PATTERNS.items()
            if name in self.enabled_patterns
        }

    def detect(self, text: str) -> List[Dict[str, Any]]:
        """检测文本中的 PII。

        Args:
            text: 待检测文本

        Returns:
            检测到的 PII 列表
        """
        results = []
        for name, pattern in self._compiled.items():
            matches = pattern.findall(text)
            for match in matches:
                if isinstance(match, tuple):
                    match = match[0]
                results.append({
                    "type": name,
                    "value": str(match)[:20] + "..." if len(str(match)) > 20 else str(match),
                    "position": text.find(str(match)) if str(match) in text else -1,
                })
        return results

    def mask(self, text: str, mask_char: str = "*") -> str:
        """脱敏处理。

        Args:
            text: 原始文本
            mask_char: 脱敏字符

        Returns:
            脱敏后的文本
        """
        masked = text
        for name, pattern in self._compiled.items():
            def replace_func(match):
                value = match.group(0)
                if len(value) <= 4:
                    return mask_char * len(value)
                return value[:2] + mask_char * (len(value) - 4) + value[-2:]
            masked = pattern.sub(replace_func, masked)
        return masked


class SensitiveWordFilter:
    """敏感词过滤器。"""

    DEFAULT_SENSITIVE_WORDS = {
        # 这里只放示例，实际使用时应根据业务需求配置
        "暴力": "high",
        "色情": "high",
        "赌博": "high",
        "毒品": "high",
        "诈骗": "high",
    }

    def __init__(self, sensitive_words: Optional[Dict[str, str]] = None):
        """初始化敏感词过滤器。

        Args:
            sensitive_words: 敏感词字典 {词: 风险等级}
        """
        self.sensitive_words = sensitive_words or dict(self.DEFAULT_SENSITIVE_WORDS)

    def add_word(self, word: str, risk_level: str = "medium"):
        """添加敏感词。"""
        self.sensitive_words[word] = risk_level

    def remove_word(self, word: str):
        """移除敏感词。"""
        self.sensitive_words.pop(word, None)

    def detect(self, text: str) -> List[Dict[str, Any]]:
        """检测敏感词。"""
        results = []
        for word, risk_level in self.sensitive_words.items():
            if word in text:
                count = text.count(word)
                results.append({
                    "word": word,
                    "risk_level": risk_level,
                    "count": count,
                })
        return results

    def filter(self, text: str, replacement: str = "***") -> str:
        """过滤敏感词。"""
        filtered = text
        for word in self.sensitive_words:
            filtered = filtered.replace(word, replacement)
        return filtered


class ContentSecurityChecker:
    """内容安全检查器。

    组合 PII 检测、敏感词过滤、有害内容检测。
    """

    def __init__(
        self,
        pii_detector: Optional[PIIDetector] = None,
        sensitive_filter: Optional[SensitiveWordFilter] = None,
        block_on_pii: bool = False,
        block_on_sensitive: bool = True,
    ):
        """初始化内容安全检查器。

        Args:
            pii_detector: PII 检测器
            sensitive_filter: 敏感词过滤器
            block_on_pii: 检测到 PII 时是否阻止
            block_on_sensitive: 检测到敏感词时是否阻止
        """
        self.pii_detector = pii_detector or PIIDetector()
        self.sensitive_filter = sensitive_filter or SensitiveWordFilter()
        self.block_on_pii = block_on_pii
        self.block_on_sensitive = block_on_sensitive

    def check(self, text: str, direction: str = "input") -> SecurityCheckResult:
        """检查内容安全性。

        Args:
            text: 待检查文本
            direction: 方向（input/output）

        Returns:
            检查结果
        """
        result = SecurityCheckResult(passed=True)

        # PII 检测
        pii_results = self.pii_detector.detect(text)
        if pii_results:
            result.pii_detected = [r["type"] for r in pii_results]
            result.issues.extend(pii_results)
            if self.block_on_pii:
                result.passed = False
                result.risk_level = "high"

        # 敏感词检测
        sensitive_results = self.sensitive_filter.detect(text)
        if sensitive_results:
            result.sensitive_words = [r["word"] for r in sensitive_results]
            result.issues.extend(sensitive_results)
            if self.block_on_sensitive:
                result.passed = False
                if any(r["risk_level"] == "high" for r in sensitive_results):
                    result.risk_level = "high"
                elif result.risk_level != "high":
                    result.risk_level = "medium"

        return result

    def sanitize(self, text: str) -> str:
        """清理内容（脱敏 + 过滤敏感词）。"""
        sanitized = self.pii_detector.mask(text)
        sanitized = self.sensitive_filter.filter(sanitized)
        return sanitized


# 全局实例
_content_checker: Optional[ContentSecurityChecker] = None


def get_content_security_checker() -> ContentSecurityChecker:
    """获取全局内容安全检查器。"""
    global _content_checker
    if _content_checker is None:
        _content_checker = ContentSecurityChecker()
    return _content_checker
