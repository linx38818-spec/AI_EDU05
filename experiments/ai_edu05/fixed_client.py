"""可复跑的测试替身。两个实验组使用同一个客户端实例。"""

import json

from packages.llm.base import LLMResponse, prompt_hash, rough_tokens
from packages.llm.programming_demo import ProgrammingDemoClient


class FixedComparisonClient(ProgrammingDemoClient):
    name = "programming-comparison-fixed"

    def complete_sync(self, messages, *, model_hint="", max_tokens=800):
        prompt = messages[-1]["content"]
        data = json.loads(prompt)
        if data.get("mode") != "react":
            response = super().complete_sync(messages, model_hint=model_hint, max_tokens=max_tokens)
        else:
            text = json.dumps(self._next(data), ensure_ascii=False)
            response = LLMResponse(text=text, model_name=self.name, model_version="1",
                                   prompt_hash=prompt_hash(messages), degraded=True)
        response.tokens_in = rough_tokens(messages[0]["content"] + prompt)
        response.tokens_out = rough_tokens(response.text)
        return response

    @staticmethod
    def _next(data):
        observations = {item["tool"]: item for item in data["observations"]}
        static = observations.get("analyze_python_code")
        if static is None:
            return {"type": "tool", "tool": "analyze_python_code"}
        findings = static.get("findings", [])
        if data["allowed_rules"] and "query_error_patterns" not in observations:
            return {"type": "tool", "tool": "query_error_patterns", "rule": data["allowed_rules"][0]}
        if "run_assignment_tests" not in observations:
            return {"type": "tool", "tool": "run_assignment_tests"}
        if not findings and "run_python_sandbox" not in observations:
            return {"type": "tool", "tool": "run_python_sandbox"}
        if "query_student_state" not in observations:
            return {"type": "tool", "tool": "query_student_state"}
        if "search_course_materials" not in observations:
            return {"type": "tool", "tool": "search_course_materials"}
        candidate = next((row for row in findings if row["code"] in {"E000", "E002"}), None)
        category = {"E000": "syntax", "E002": "function_parameter"}
        return {
            "type": "finish", "error_type": category[candidate["code"]] if candidate else None,
            "line": candidate["line"] if candidate else None,
            "hint": "请用一个最小输入手动跟踪程序，指出哪一步开始偏离预期。",
        }
