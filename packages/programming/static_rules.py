"""宿主可选的声明式 AST 规则。JSON 规则只做结构匹配。"""

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ExpressionRule:
    code: str
    expression: str
    description: str
    suggestion: str

    def signature(self) -> str:
        return ast.dump(ast.parse(self.expression, mode="eval").body)


class RuleRegistry:
    def __init__(self, rules=()):
        self.rules = {}
        self.signatures = {}
        for rule in rules:
            if (not isinstance(rule.code, str) or not re.fullmatch(r"P[0-9]{3}", rule.code)
                    or rule.code in self.rules
                    or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 200
                           for value in
                           (rule.expression, rule.description, rule.suggestion))):
                raise ValueError("编程静态规则配置无效。")
            self.signatures[rule.code] = rule.signature()
            self.rules[rule.code] = rule

    @classmethod
    def from_file(cls, path: Path):
        with path.open("rb") as handle:
            raw = handle.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("编程静态规则文件超出上限。")
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) > 32:
            raise ValueError("编程静态规则数量无效。")
        return cls(ExpressionRule(**item) for item in data)

    def matches(self, tree: ast.AST):
        by_type = {signature.split("(", 1)[0] for signature in self.signatures.values()}
        for node in ast.walk(tree):
            if type(node).__name__ in by_type and isinstance(node, ast.expr):
                signature = ast.dump(node)
                for code, target in self.signatures.items():
                    if signature == target:
                        yield self.rules[code], node.lineno
