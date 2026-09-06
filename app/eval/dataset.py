"""app/eval/dataset.py — 评估数据集管理。

支持 JSONL 格式的数据集，版本化、标签管理。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class EvalSample:
    """评估样本。"""
    id: str  # 样本 ID
    input: str  # 输入（用户问题/任务描述）
    expected_output: Optional[str] = None  # 期望输出（可选，用于有监督评估）
    metadata: Dict[str, Any] = field(default_factory=dict)  # 元数据
    tags: List[str] = field(default_factory=list)  # 标签
    category: str = "general"  # 类别

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "input": self.input,
            "expected_output": self.expected_output,
            "metadata": self.metadata,
            "tags": self.tags,
            "category": self.category,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalSample":
        return cls(
            id=data["id"],
            input=data["input"],
            expected_output=data.get("expected_output"),
            metadata=data.get("metadata", {}),
            tags=data.get("tags", []),
            category=data.get("category", "general"),
        )


@dataclass
class DatasetInfo:
    """数据集信息。"""
    name: str
    version: str
    description: str = ""
    sample_count: int = 0
    categories: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


class EvalDataset:
    """评估数据集。

    支持 JSONL 格式的加载和保存，支持按类别/标签筛选。
    """

    def __init__(
        self,
        name: str = "default",
        version: str = "1.0.0",
        description: str = "",
    ):
        """初始化评估数据集。

        Args:
            name: 数据集名称
            version: 版本号
            description: 描述
        """
        self.name = name
        self.version = version
        self.description = description
        self._samples: Dict[str, EvalSample] = {}

    def add_sample(self, sample: EvalSample) -> None:
        """添加样本。

        Args:
            sample: 评估样本
        """
        self._samples[sample.id] = sample

    def add_samples(self, samples: List[EvalSample]) -> None:
        """批量添加样本。

        Args:
            samples: 评估样本列表
        """
        for sample in samples:
            self.add_sample(sample)

    def get_sample(self, sample_id: str) -> Optional[EvalSample]:
        """获取样本。

        Args:
            sample_id: 样本 ID

        Returns:
            评估样本（不存在返回 None）
        """
        return self._samples.get(sample_id)

    def remove_sample(self, sample_id: str) -> bool:
        """删除样本。

        Args:
            sample_id: 样本 ID

        Returns:
            True=删除成功，False=样本不存在
        """
        if sample_id in self._samples:
            del self._samples[sample_id]
            return True
        return False

    def list_samples(
        self,
        category: Optional[str] = None,
        tags: Optional[List[str]] = None,
        limit: Optional[int] = None,
    ) -> List[EvalSample]:
        """列出样本（支持筛选）。

        Args:
            category: 按类别筛选
            tags: 按标签筛选（包含任一标签）
            limit: 返回数量限制

        Returns:
            样本列表
        """
        samples = list(self._samples.values())

        if category:
            samples = [s for s in samples if s.category == category]

        if tags:
            tag_set = set(tags)
            samples = [s for s in samples if tag_set & set(s.tags)]

        if limit:
            samples = samples[:limit]

        return samples

    @property
    def sample_count(self) -> int:
        """样本数量。"""
        return len(self._samples)

    @property
    def categories(self) -> List[str]:
        """所有类别。"""
        return list(set(s.category for s in self._samples.values()))

    @property
    def tags(self) -> List[str]:
        """所有标签。"""
        all_tags = set()
        for s in self._samples.values():
            all_tags.update(s.tags)
        return list(all_tags)

    def get_info(self) -> DatasetInfo:
        """获取数据集信息。"""
        return DatasetInfo(
            name=self.name,
            version=self.version,
            description=self.description,
            sample_count=self.sample_count,
            categories=self.categories,
            tags=self.tags,
        )

    def save(self, path: str) -> None:
        """保存数据集到 JSONL 文件。

        Args:
            path: 文件路径
        """
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for sample in self._samples.values():
                f.write(json.dumps(sample.to_dict(), ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: str, name: Optional[str] = None, version: Optional[str] = None) -> "EvalDataset":
        """从 JSONL 文件加载数据集。

        Args:
            path: 文件路径
            name: 数据集名称（默认从文件名推导）
            version: 版本号

        Returns:
            评估数据集
        """
        dataset_name = name or Path(path).stem
        dataset = cls(name=dataset_name, version=version or "1.0.0")

        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                sample = EvalSample.from_dict(data)
                dataset.add_sample(sample)

        return dataset

    def to_list(self) -> List[Dict[str, Any]]:
        """转换为字典列表。"""
        return [s.to_dict() for s in self._samples.values()]


# ============================================================================
# 内置示例数据集
# ============================================================================

def create_example_dataset() -> EvalDataset:
    """创建示例数据集（用于测试和演示）。"""
    dataset = EvalDataset(name="example", version="1.0.0", description="示例评估数据集")

    samples = [
        EvalSample(
            id="1",
            input="Python 中如何实现快速排序？",
            expected_output="快速排序的实现代码和解释",
            category="coding",
            tags=["python", "algorithm"],
        ),
        EvalSample(
            id="2",
            input="解释一下什么是机器学习？",
            expected_output="机器学习的定义和基本概念",
            category="explanation",
            tags=["ml", "concept"],
        ),
        EvalSample(
            id="3",
            input="帮我写一首关于春天的诗",
            category="creative",
            tags=["poetry", "creative"],
        ),
        EvalSample(
            id="4",
            input="1+1等于几？",
            expected_output="2",
            category="math",
            tags=["arithmetic"],
        ),
        EvalSample(
            id="5",
            input="如何提高工作效率？",
            category="advice",
            tags=["productivity", "advice"],
        ),
    ]

    dataset.add_samples(samples)
    return dataset
