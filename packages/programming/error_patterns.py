"""错误规则目录与教师确认的错误模式查询。"""

from dataclasses import dataclass
from typing import Literal

from packages.agents.review import rule_kp_map
from packages.errors.service import list_patterns
from packages.graph.repo import get_kp
from packages.programming.static_rules import RuleRegistry


@dataclass
class RuleInfo:
    rule_code: str
    description: str
    kp_codes: list[str]
    reliable: bool
    source: str


@dataclass
class PatternInfo:
    pattern_id: int
    description: str
    occurrence_count: int
    teacher_verified: bool
    root_cause_kp_code: str | None


@dataclass
class ErrorPatternResult:
    status: Literal["ok", "not_found"]
    rule: RuleInfo | None
    kp_code: str | None
    patterns: list[PatternInfo]
    evidence_count: int
    confidence: None = None


def query_rule(rule_code: str, registry: RuleRegistry | None = None) -> ErrorPatternResult:
    extension = registry.rules.get(rule_code) if registry else None
    if extension is not None:
        info = RuleInfo(rule_code, extension.description, [], False, "programming-static-rule-registry")
        return ErrorPatternResult("ok", info, None, [], 1)
    rule = rule_kp_map().get(rule_code)
    if rule is None:
        return ErrorPatternResult("not_found", None, None, [], 0)
    info = RuleInfo(rule_code, rule["desc"], rule["kp_codes"], rule["reliable"],
                    "data/seed/rule_kp_map.yaml")
    return ErrorPatternResult("ok", info, None, [], 1)


def query_patterns(kp_id: int, kp_code: str, course_id: int, limit: int) -> ErrorPatternResult:
    """由调用方先验证访问权限，再查询已确认记录。"""
    patterns = []
    for row in list_patterns(kp_id, verified_only=True, limit=limit, include_samples=False):
        root = get_kp(row.root_cause_kp_id) if row.root_cause_kp_id is not None else None
        root_code = root.code if root is not None and root.course_id == course_id else None
        patterns.append(PatternInfo(row.id, row.description, row.occurrence_count,
                                    bool(row.teacher_verified), root_code))
    return ErrorPatternResult("ok" if patterns else "not_found", None, kp_code, patterns, len(patterns))
