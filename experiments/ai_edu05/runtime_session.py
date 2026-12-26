"""Runtime error evidence is shared by the two experiment controllers."""
from copy import deepcopy

from packages.programming.runtime_evidence import bounded_trace
from packages.programming.runtime_probes import RECIPES, runtime_options, runtime_variant
from .verified_session import VerifiedSession


class RuntimeSession(VerifiedSession):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.runtime_plans=None
        self.runtime_choice=None

    def _summarize(self,name,content):
        row=super()._summarize(name,content)
        if name=="run_assignment_tests" and row.get("status")=="ok":
            traces={c["case_id"]:bounded_trace(c.get("runtime_trace")) for c in content["cases"]}
            for case in row["cases"]:
                trace=traces.get(case["id"])
                if (trace and case["status"]=="runtime_error" and trace["kind"]==case.get("exception_hint")
                        and trace["stack"][-1]==case.get("trigger_line")):
                    case["runtime_trace"]=trace
        return row

    def _options(self):
        original=self._original("run_assignment_tests")
        if not original or original["status"]!="ok":
            return []
        if self.runtime_plans is None:
            self.runtime_plans=runtime_options(self.scope.source,original.get("cases",[]))
        return self.runtime_plans

    def _in_runtime(self):
        return any(c.get("runtime_trace") for c in self._original("run_assignment_tests").get("cases",[]))

    def _request(self,role):
        request=super()._request(role)
        if role!="hint" and self._in_runtime():
            request.pop("available_sites",None)
            request["runtime_candidates"]=[row for row,_,_ in self._options()]
            request["runtime_probes"]=RECIPES
            request["task_instruction"]=(
                "若有运行时证据，仅从 runtime_candidates 按题意选候选。"
                "candidate 保持对应 probe、line、site，必要时给一个 backup。"
                "trigger_line 是异常触发点，line 是候选修订点。"
                "无适用候选返回 null，不能生成自由补丁。"
                + ("ReAct 可先观察获准工具。诊断后返回一句教学追问。" if role=="react" else "")
            )
        return request

    def _candidate_schema(self):
        base=super()._candidate_schema()
        if not self._in_runtime():
            return base
        schema=deepcopy(base)
        schema["anyOf"][0]["properties"]["probe"]["enum"] += sorted(RECIPES)
        return schema

    def _candidate_kind(self,candidate):
        return "runtime" if self.runtime_choice is not None else super()._candidate_kind(candidate)

    def _variant(self,candidate):
        if self.runtime_choice is not None:
            return runtime_variant(self.scope.source,self.runtime_choice)
        return super()._variant(candidate)

    async def _test_choice(self,candidate):
        if not self._in_runtime():
            return await super()._test_choice(candidate)
        matches=[item for item in self._options() if item[0]["probe"]==candidate["probe"]
                 and item[0]["line"]==candidate["line"]
                 and ("site" not in candidate or item[0]["site"]==candidate["site"])]
        if len(matches)!=1:
            self.candidates.append(candidate)
            self.note("model_result",status="candidate",hypothesis_id=candidate["probe"])
            return self._record(candidate,"uncertain","candidate_without_runtime_link")
        self.runtime_choice=matches[0]
        public=self.runtime_choice[0]
        self.note("runtime_link",root_site_line=public["line"],trigger_line=public["trigger_line"],
                  evidence=public["evidence"])
        try:
            return await super()._test_choice(candidate)
        finally:
            self.runtime_choice=None

    def publish(self,reply):
        result=super().publish(reply)
        result["verifier"]="runtime-evidence-v1"
        return result
