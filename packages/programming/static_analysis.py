"""为编程辅导提供有输入与输出边界的只读静态分析。"""

from dataclasses import dataclass, field
from typing import Literal

from packages.agents.review import ReviewFinding, StaticAnalyzer
from packages.programming.static_rules import RuleRegistry
from packages.programming.verification import sites


MAX_SOURCE_CHARS = 16_384
MAX_SOURCE_LINES = 400
MAX_DIAGNOSTICS = 100


class StaticAnalysisInputError(ValueError):
    """输入内容或复杂度超出分析边界。"""


@dataclass
class StaticDiagnostic:
    rule: str
    line: int
    category: str
    severity: str
    message: str
    suggestion: str


@dataclass
class StaticAnalysisResult:
    status: Literal["ok", "syntax_error"]
    diagnostics: list[StaticDiagnostic]
    evidence_count: int
    confidence: None
    truncated: bool
    # Structural opportunities only, never confirmed defects.
    probe_sites: list[dict] = field(default_factory=list)


def analyze_source(source: str, registry: RuleRegistry | None = None) -> StaticAnalysisResult:
    """把源代码作为文本交给原分析器，并投影为调用方可用的诊断。"""
    if len(source) > MAX_SOURCE_CHARS:
        raise StaticAnalysisInputError(f"源码最多允许 {MAX_SOURCE_CHARS} 个字符。")
    if not source.strip():
        raise StaticAnalysisInputError("源码不能为空或全是空白。")
    if len(source.splitlines()) > MAX_SOURCE_LINES:
        raise StaticAnalysisInputError(f"源码最多允许 {MAX_SOURCE_LINES} 行。")

    def registered_findings(tree):
        return [
            ReviewFinding(file="submission.py", line=line, category="logic", severity="warn",
                          rule=rule.code, message=rule.description, suggestion=rule.suggestion)
            for rule, line in registry.matches(tree)
        ]

    # 文件名只用于原分析器的诊断元数据，无磁盘读取。
    try:
        findings = StaticAnalyzer().analyze_source(
            "submission.py", source, extra_findings=registered_findings if registry else None,
        )
    except RecursionError:
        raise StaticAnalysisInputError("源码结构超出当前分析深度。") from None
    except UnicodeError:
        raise StaticAnalysisInputError("源码包含无法解析的 Unicode 字符。") from None

    diagnostics = [
        StaticDiagnostic(
            rule=finding.rule,
            line=finding.line,
            category=finding.category,
            severity=finding.severity,
            message=finding.message,
            suggestion=finding.suggestion,
        )
        for finding in findings[:MAX_DIAGNOSTICS]
    ]
    return StaticAnalysisResult(
        status="syntax_error" if any(finding.rule == "E000" for finding in findings) else "ok",
        diagnostics=diagnostics,
        evidence_count=len(findings),
        confidence=None,
        probe_sites=sites(source),
        truncated=len(findings) > MAX_DIAGNOSTICS,
    )
