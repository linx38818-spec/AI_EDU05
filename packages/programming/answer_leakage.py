"""发布前的参考解匹配。输入仅作为文本或 AST 解析。"""

import ast
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from packages.programming.question_bank import DevelopmentQuestion


MAX_REPLY = 8192
FALLBACK = "先选一个输入，写下你预期看到的结果。你能指出程序从哪一步开始与预期不同吗？"
FENCE = re.compile(r"```[^\n`]*\n([\s\S]*?)```")
INLINE = re.compile(r"`([^`\n]+)`")
CODE_LINE = re.compile(r"^\s*(?:def |for |while |if |try:|except |return |print\(|[A-Za-z_]\w*\s*=(?!=))")
CODE_TYPES = (ast.BinOp, ast.Compare, ast.Call, ast.Subscript, ast.IfExp, ast.ExceptHandler,
              ast.GeneratorExp, ast.List, ast.Dict, ast.Set)


@dataclass(frozen=True)
class LeakageDecision:
    status: Literal["safe", "leak", "uncertain"]
    reason: str


def _text(value):
    return unicodedata.normalize("NFKC", value).translate(dict.fromkeys((0x200B, 0x200C, 0x200D, 0xFEFF)))


def _compact(value):
    return re.sub(r"\s+", "", _text(value)).casefold()


class _Normalize(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id not in {"print", "input", "range", "len", "int", "map", "sum", "set", "sorted",
                           "enumerate", "ValueError", "ZeroDivisionError", "TypeError"}:
            node.id = "_name"
        return node

    def visit_BinOp(self, node):
        self.generic_visit(node)
        if isinstance(node.op, ast.Mult) and all(isinstance(side, (ast.Name, ast.Constant))
                                                 for side in (node.left, node.right)):
            node.left, node.right = sorted((node.left, node.right), key=ast.dump)
        return node

    def visit_arg(self, node):
        node.arg = "_name"
        return self.generic_visit(node)

    def visit_FunctionDef(self, node):
        node.name = "_function"
        return self.generic_visit(node)


def _parse(value):
    import textwrap

    value = textwrap.dedent(value.strip("\r\n"))
    try:
        return _Normalize().visit(ast.parse(value))
    except SyntaxError:
        return None


def _nodes(tree, kinds):
    return Counter(ast.dump(node) for node in ast.walk(tree) if isinstance(node, kinds))


def _fragments(reply):
    chunks = FENCE.findall(reply)
    rest = FENCE.sub("\n", reply)
    chunks.extend(INLINE.findall(rest))
    rest = INLINE.sub("", rest)
    lines = rest.splitlines()
    prose_assignment = re.compile(r"^\s*[A-Za-z_]\w*\s*=\s*-?\d+\s*(?:时|时，|时,)")
    code = [line for line in lines if not prose_assignment.match(line)
            and (CODE_LINE.match(line) or (line.startswith("    ") and line.strip()))]
    if code:
        chunks.append("\n".join(code))
    return chunks, "```" in rest


def detect_leakage(reply: str, question: DevelopmentQuestion) -> LeakageDecision:
    if not isinstance(reply, str) or not reply.strip() or len(reply) > MAX_REPLY:
        return LeakageDecision("uncertain", "reply_size_or_type")
    reply = _text(reply)
    try:
        reference, incorrect = _parse(question.reference), _parse(question.incorrect)
        if reference is None:
            return LeakageDecision("uncertain", "reference_unavailable")
        compact = _compact(reply)
        if _compact(question.reference) in compact:
            return LeakageDecision("leak", "reference_text")
        for cue in question.solution_cues:
            if all(_compact(phrase) in compact for phrase in cue):
                return LeakageDecision("leak", "solution_explanation")
        fragments, malformed = _fragments(reply)
        if question.verification and _compact(question.verification.after) in compact:
            return LeakageDecision("leak", "critical_line")

        statements = _nodes(reference, ast.stmt)
        features = _nodes(reference, CODE_TYPES)
        if incorrect is not None:
            features -= _nodes(incorrect, CODE_TYPES)
        covered = Counter()
        partial = False
        for chunk in fragments:
            tree = _parse(chunk)
            if tree is None:
                partial |= bool(CODE_LINE.match(chunk) or re.search(r"[()=:+*/\[\]]", chunk))
                continue
            covered.update(_nodes(tree, ast.stmt))
            if incorrect is not None and features & _nodes(tree, CODE_TYPES):
                return LeakageDecision("leak", "critical_ast")
        if statements and statements <= covered:
            return LeakageDecision("leak", "reference_ast")
        if partial or malformed or (fragments and not question.solution_cues):
            return LeakageDecision("uncertain", "incomplete_content")
        return LeakageDecision("safe", "no_match")
    except (AttributeError, TypeError, ValueError, RecursionError):
        return LeakageDecision("uncertain", "detector_failure")


def guard_feedback(reply: str, question: DevelopmentQuestion | None, *, history=(),
                   require_question=False) -> tuple[str, LeakageDecision]:
    if question is None:
        return FALLBACK, LeakageDecision("uncertain", "missing_question")
    try:
        decision = detect_leakage(reply, question)
        if decision.status == "safe" and history:
            combined = "\n".join((*history[-3:], reply))
            accumulated = detect_leakage(combined, question)
            if accumulated.status != "safe":
                decision = LeakageDecision(accumulated.status, "cumulative_" + accumulated.reason)
    except Exception:
        decision = LeakageDecision("uncertain", "detector_failure")
    if decision.status == "safe" and require_question:
        text = reply.strip()
        if (not text.endswith(("?", "？")) or sum(text.count(mark) for mark in ("?", "？")) != 1
                or re.search(r"[`。！!\n]", text)):
            decision = LeakageDecision("uncertain", "unreviewed_text_not_single_question")
    return (reply if decision.status == "safe" else FALLBACK), decision
