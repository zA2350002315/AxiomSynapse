"""Select relevant, non-duplicate program capabilities for the model prompt."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from app.retrieval import relevance, tokenize

_MIN_RELEVANCE = 0.1
_MAX_CANDIDATES = 8
_MAX_PROMPT_BYTES = 8192
_FIELD_ALIASES = {
    "city": ("城市", "地点", "地方"),
    "location": ("地点", "位置", "地方"),
}


def _schema_terms(schema: Any) -> List[str]:
    if not isinstance(schema, dict):
        return []
    terms = [str(schema.get("description", ""))]
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, field in properties.items():
            terms.append(str(name))
            terms.extend(_FIELD_ALIASES.get(str(name).lower(), ()))
            terms.extend(_schema_terms(field))
    return terms


def _candidate_text(program: Dict[str, Any]) -> str:
    return " ".join([
        str(program.get("capability", "")),
        str(program.get("task_description", "")),
        " ".join(program.get("preconditions") or []),
        " ".join(program.get("outputs") or []),
        " ".join(program.get("match_keywords") or []),
        " ".join(_schema_terms(program.get("input_schema"))),
    ])


def program_prompt_entry(program: Dict[str, Any]) -> Dict[str, Any]:
    """Return the exact program fields shown in the model's capability directory."""
    return {
        "id": program.get("id", ""),
        "capability": program.get("capability", ""),
        "task_example": program.get("task_description", ""),
        "preconditions": program.get("preconditions") or [],
        "input_schema": program.get("input_schema") or {},
        "outputs": program.get("outputs") or [],
        "side_effects": program.get("side_effects") or [],
    }


def _contract_key(program: Dict[str, Any]) -> tuple:
    capability = "".join(sorted(
        char.lower() for char in str(program.get("capability", "")) if char.isalnum()))
    preconditions = tuple(sorted(tokenize(" ".join(program.get("preconditions") or []))))
    outputs = tuple(sorted(tokenize(" ".join(program.get("outputs") or []))))
    schema = json.dumps(program.get("input_schema") or {}, sort_keys=True, ensure_ascii=False)
    side_effects = tuple(sorted(str(item) for item in program.get("side_effects") or []))
    return capability, preconditions, outputs, schema, side_effects


def _quality_speed_rank(program: Dict[str, Any], order: int) -> tuple:
    business = (program.get("feedback") or {}).get("business") or {}
    quality_known = bool(business.get("sample_sufficient"))
    quality = business.get("success_rate") if quality_known else None
    performance = program.get("performance") or {}
    speed_known = bool(performance.get("sample_sufficient"))
    latency = performance.get("avg_latency_ms") if speed_known else None
    return (
        0 if quality_known else 1,
        -float(quality) if quality is not None else 0.0,
        0 if latency is not None else 1,
        float(latency) if latency is not None else float("inf"),
        order,
    )


def select_program_candidates(query: str, programs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep up to eight relevant routed programs and one representative per contract."""
    groups: Dict[tuple, tuple[tuple, float, Dict[str, Any], int]] = {}
    for order, program in enumerate(programs):
        if not program.get("routed"):
            continue
        score = relevance(query, _candidate_text(program))
        if score < _MIN_RELEVANCE:
            continue
        key = _contract_key(program)
        rank = _quality_speed_rank(program, order)
        current = groups.get(key)
        if current is None or rank < current[0]:
            groups[key] = (rank, score, program, order)
    chosen = sorted(groups.values(), key=lambda item: (-item[1], item[3]))
    selected = []
    prompt_bytes = 2  # JSON array brackets
    for _, _, program, _ in chosen:
        if len(selected) >= _MAX_CANDIDATES:
            break
        entry = program_prompt_entry(program)
        entry_bytes = len(json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        separator_bytes = 2 if selected else 0  # comma and space from json.dumps
        if prompt_bytes + separator_bytes + entry_bytes > _MAX_PROMPT_BYTES:
            continue
        selected.append(program)
        prompt_bytes += separator_bytes + entry_bytes
    return selected
