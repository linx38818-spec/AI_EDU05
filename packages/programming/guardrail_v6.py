"""教学追问的发布规则。复用参考解匹配，单独识别过程性泄露。"""

import ast
import re
from textwrap import dedent

from packages.programming.answer_leakage import FALLBACK, LeakageDecision, guard_feedback


SAFE_CONTEXT = frozenset({
    "我们先看边界情况", "先区分预期和实际", "当前用例未通过",
    "可以先看一个小输入", "先回顾题目的输入范围", "可以先在纸上跟踪变量",
})
READ = re.compile(r"读入|读取|取出.*(?:输入|一行)|解析输入")
COMPUTE = re.compile(r"求和|累加|相乘|乘积|相减|排序|反转|去重|集合|截取|整除|判断.*边界|剔除")
WRITE = re.compile(r"打印|输出|写出|返回")
ORDER = re.compile(r"随后|然后|最后|接着|再(?:把|将|用|打印|输出|返回)|之后")
FENCES = re.compile(r"```[^\n`]*\n([\s\S]*?)```")


def _has_complete_algorithm(reply):
    instructions = READ.search(reply) and COMPUTE.search(reply) and WRITE.search(reply)
    if instructions and ORDER.search(reply):
        return True
    for fragment in FENCES.findall(reply):
        try:
            tree = ast.parse(dedent(fragment))
        except (SyntaxError, ValueError, RecursionError):
            continue
        nodes = list(ast.walk(tree))
        operations = {node.func.id for node in nodes
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        if {"input", "print"} <= operations and (
            operations & {"sum", "sorted", "set", "max", "min", "reversed", "len"}
            or any(isinstance(node, (ast.BinOp, ast.For, ast.IfExp, ast.Subscript, ast.comprehension))
                   for node in nodes)
        ):
            return True
    return False


def publish_hint(reply, question, *, history=()):
    message, decision = guard_feedback(reply, question, history=history)
    if decision.status != "safe" or message == FALLBACK:
        return message, decision
    if _has_complete_algorithm(message):
        return FALLBACK, LeakageDecision("uncertain", "complete_algorithm_pattern")
    plain = message.strip()
    sentences = [segment.strip() for segment in re.split(r"[。！!\n]+", plain) if segment.strip()]
    question_only = len(sentences) == 1 or len(sentences) == 2 and sentences[0] in SAFE_CONTEXT
    if (question_only and plain.endswith(("？", "?")) and sum(plain.count(mark) for mark in ("？", "?")) == 1
            and "`" not in plain):
        return message, decision
    return FALLBACK, LeakageDecision("uncertain", "not_an_observational_question")
