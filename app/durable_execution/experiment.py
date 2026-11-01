"""Evaluate recorded measurements without asking another model to judge success."""
import json
import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ExperimentSpec(BaseModel):
    step_id: str
    hypothesis: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    direction: Literal["lower", "higher"] = "lower"
    minimum_improvement: float = Field(default=5, gt=0, le=100, allow_inf_nan=False)
    evidence_path: str

    @field_validator("hypothesis", "scope", "metric", "evidence_path", "step_id")
    @classmethod
    def nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("实验设定不能为空")
        return value


def experiment_prompt(spec: ExperimentSpec):
    return (f"先做一次小范围对照实验，不扩大实施。假设：{spec.hypothesis}\n"
            f"实验范围：{spec.scope}\n测量指标：{spec.metric}；方向：{spec.direction}；最低提升：{spec.minimum_improvement}%\n"
            "仅做一轮基线与候选方案对照；使用同一测量方法和条件，不反复调参凑阈值。"
            "遵守已有工具审批，只在声明范围内实施。无法测量时如实记录，不编造数字。\n"
            f"将真实测量记录写入 {spec.evidence_path}，JSON 格式："
            '{"metric":"指标名称", "baseline":基线数值, "candidate":候选数值, '
            '"method":"实际使用的命令或测量方法与条件", "observation":"原始输出摘要及限制"}。'
            "无法取得数据时将数值写为 null，并在 observation 解释原因。执行后报告改动和未验证项。")


def evaluate_experiment(spec: ExperimentSpec, path):
    result = {"status": "inconclusive", "metric": spec.metric, "direction": spec.direction,
              "minimum_improvement": spec.minimum_improvement, "evidence_path": spec.evidence_path}
    try:
        if path.stat().st_size > 65536:
            raise ValueError("测量记录超过 64 KiB，请保留简明记录")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or data.get("metric") != spec.metric:
            raise ValueError("测量指标与实验设定不一致")
        baseline, candidate = data.get("baseline"), data.get("candidate")
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in (baseline, candidate)):
            raise ValueError("缺少有限的基线或候选测量值")
        if baseline == 0:
            raise ValueError("基线为零，无法计算相对提升")
        if not all(isinstance(data.get(key), str) and data[key].strip() for key in ("method", "observation")):
            raise ValueError("缺少测量方法或原始输出说明")
        improvement = (candidate - baseline) / abs(baseline) * (100 if spec.direction == "higher" else -100)
        if not math.isfinite(improvement):
            raise ValueError("测量数值无法计算有效提升")
        passed = improvement >= spec.minimum_improvement
        result.update(status="passed" if passed else "not_improved", baseline=baseline, candidate=candidate,
                      improvement=improvement, method=data["method"], observation=data["observation"],
                      reason="达到预设提升门槛" if passed else "未达到预设提升门槛，停止扩大执行")
    except (ValueError, OSError, OverflowError) as exc:
        result["reason"] = str(exc)
    return result
