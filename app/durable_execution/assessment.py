"""Validated proposal estimates and references to actually recorded source reads."""
import json
from pydantic import BaseModel,ConfigDict,Field,StrictFloat
from typing import Annotated


class Dimension(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(min_length=1,max_length=150)
    weight: float = Field(default=1,gt=0,le=100,allow_inf_nan=False)


class ProposalEstimate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    summary: str = Field(min_length=1,max_length=4000)
    scores: dict[str,Annotated[StrictFloat,Field(ge=1,le=5,allow_inf_nan=False)] | None]
    reasoning: dict[str,str]
    references: list[str] = Field(default_factory=list,max_length=30)
    risks: list[str] = Field(default_factory=list,max_length=15)


def parse_estimate(text,dimensions,sources):
    try:
        raw=text.strip()
        if raw.startswith("```"):
            raw="\n".join(raw.splitlines()[1:-1])
        estimate=ProposalEstimate.model_validate(json.loads(raw))
        scores={}
        for dimension in dimensions:
            score=estimate.scores.get(dimension.id)
            if score is not None and not 1 <= score <= 5:
                raise ValueError("评分不在 1 至 5 范围")
            scores[dimension.id]=score
        references=[{"path":path,**sources[path]} for path in dict.fromkeys(estimate.references) if path in sources]
        return {"status":"structured","summary":estimate.summary,"scores":scores,
                "reasoning":estimate.reasoning,"risks":estimate.risks,"references":references,
                "unverified_references":[path for path in estimate.references if path not in sources],"provenance":"model_estimate"}
    except (ValueError,TypeError):
        return {"status":"unstructured","summary":text,"scores":{},"references":[],"risks":[],"provenance":"model_estimate"}
