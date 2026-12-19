"""固定模型按公开题面、原始提交和工具观察选择候选。"""

import ast
import json

from packages.llm.base import LLMResponse, prompt_hash, rough_tokens


HINT = "你能先选一个具体输入，手算预期结果，再说明程序在哪一步偏离吗？"


class MockModel:
    record_mock = True

    def complete_sync(self, messages, *, max_tokens):
        prompt = messages[-1]["content"]
        request = json.loads(prompt)["request"]
        observed = {row["tool"]: row for row in request["observations"]}
        stage = request["stage"]
        if stage == "hint":
            value = {"hint": HINT}
        elif stage == "plan":
            value = {"candidate": propose(request, observed)}
        else:
            value = self._action(request, observed)
        proposal=value.get("candidate")
        if proposal and "knowledge_catalog" in request:
            topics={"range_stop":"iteration","mutable_default":"functional","add_to_mul":"arithmetic",
                    "syntax":"syntax","dict_default":"mappings","inclusive_threshold":"comparison",
                    "reverse_slice":"sequences","even_parity":"arithmetic","lowercase":"strings",
                    "sub_to_add":"arithmetic","floor_division":"arithmetic"}
            topic=topics.get(proposal["probe"])
            if topic in request["knowledge_catalog"]:
                value["knowledge_point"]=topic
        text = json.dumps(value, ensure_ascii=False)
        return LLMResponse(text=text, model_name="programming-mock-v5", model_version="1",
                           prompt_hash=prompt_hash(messages), tokens_in=rough_tokens(prompt),
                           tokens_out=rough_tokens(text), degraded=True)

    @staticmethod
    def _action(request, observed):
        for tool in ("analyze_python_code", "run_assignment_tests", "run_python_sandbox"):
            if tool not in observed:
                return {"tool": tool}
        candidate = propose(request, observed)
        if candidate and "verify_candidate" not in observed:
            return {"tool": "verify_candidate", "candidate": candidate}
        for tool in ("query_student_state", "search_course_materials"):
            if tool not in observed and len(request["observations"]) < 6:
                return {"tool": tool}
        return {"hint": HINT}


def propose(request, observed):
    for item in observed.get("analyze_python_code", {}).get("findings", []):
        if item["code"] in {"E000", "E002"}:
            return {"line": item["line"], "probe": "syntax" if item["code"] == "E000" else "mutable_default"}
    task = request["task"]
    try:
        statements = sorted(ast.walk(ast.parse(request["submission"])), key=lambda node: getattr(node, "lineno", 0))
    except SyntaxError:
        return None
    for node in statements:
        probe = None
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Add) and "面积" in task:
                probe = "add_to_mul"
            elif isinstance(node.op, ast.Sub) and "偏移量" in task:
                probe = "sub_to_add"
            elif isinstance(node.op, ast.Div) and "整组" in task:
                probe = "floor_division"
        if isinstance(node, ast.Compare):
            if "至少" in task or "达到" in task:
                if isinstance(node.ops[0], ast.Gt):
                    probe = "inclusive_threshold"
            elif "偶数" in task and isinstance(node.left, ast.BinOp):
                probe = "even_parity"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range":
            if len(node.args) == 2 and "含 n" in task:
                probe = "range_stop"
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                and isinstance(node.slice, ast.Name) and "出现次数" in task):
            probe = "dict_default"
        if isinstance(node, ast.Slice) and "逆序" in task:
            probe = "reverse_slice"
        if isinstance(node, ast.Assign) and "忽略大小写" in task:
            probe = "lowercase"
        if probe:
            return {"line": node.lineno, "probe": probe}
    return None
