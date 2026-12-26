"""R02 shared gate. LangGraph chooses ReAct actions. The deterministic arm owns its schedule."""
import asyncio
from copy import deepcopy
from time import monotonic

from packages.programming.guardrail_v6 import publish_hint
from packages.programming.verification import KINDS, NULLABLE, case_map, compare, prepare, sites, syntax_line
from .experiment_agents import HINT_SCHEMA, PLAN_SCHEMA, MAX_CONTAINERS, LIMIT_TOOLS, LIMIT_SECONDS, react
from .react_baseline import Scope
from .stage10.evaluate import COURSE, ResearchSession

VERSION = "r02-sites-v1"


class VerifiedSession(ResearchSession):
    def __init__(self,*args,bounded=False,**kwargs):
        super().__init__(*args,**kwargs)
        self.bounded=bounded
        self.index=sites(self.scope.source)
        self.variants=set()
        self.backup=None
        self.terminal=False
        self.accepted_topic=None
        self.proposal_topic=None

    def _request(self,role):
        request=super()._request(role)
        request["probes"]={k:KINDS[k] for k in ("syntax","dict_default","mutable_default","reverse_slice",
                                                   "even_parity","lowercase")}
        if role!="hint":
            request["available_sites"]=self.index[:24]
            request["task_instruction"]+=(
                " 优先选择 available_sites 内与题意匹配的 site、line、probe（options 中的一个）。"
                "下划线分隔的运算符对表示从前者变为后者。异常触发行仅为线索。"
                "可另给一个独立的 backup 候选。禁止提交代码补丁。语法候选只用 syntax 和原稿行号。")
        request["constraints"].append("测试只能支持限定用例下的方向。不得把异常线索或未验证猜测说成事实。")
        return request

    def _candidate_schema(self):
        return NULLABLE

    async def ask(self,purpose,schema):
        contract=deepcopy(schema)
        for node in contract.get("oneOf",(contract,)):
            props=node["properties"]
            if "candidate" in props:
                props["candidate"]=self._candidate_schema()
                props["backup"]=props["candidate"]
        self.knowledge_prediction=None
        response=await super().ask(purpose,contract)
        self.backup=None
        if response:
            if response.get("candidate"):
                self.proposal_topic=response.get("knowledge_point",self.knowledge_prediction)
            backup=response.pop("backup",None)
            if response.get("candidate") and backup and backup!=response["candidate"]:
                self.backup=backup
        return response

    async def action(self,name,rule=None):
        # Only successful observations of the identical original within this turn.
        prior=self._original(name)
        if name in ("run_assignment_tests","analyze_python_code","run_python_sandbox") and prior.get("status") in ("ok","syntax_error"):
            self.note("reuse",tool=name)
            return prior
        return await super().action(name,rule)

    async def _call(self,name,arguments,phase="original"):
        if self.bounded and name=="run_assignment_tests":
            # Late model decisions still need a full diagnostic opportunity.
            # Reserve the final 1.5 seconds of the 8-second target for feedback.
            window=6.5 if phase=="probe" else 5.35
            remaining=int((self.started+window-monotonic())*1000)
            if remaining<250:
                self.note("diagnostic_budget",tool=name,phase=phase,status="deferred")
                return {"tool":name,"status":"budget_exhausted"}
            ceiling=2600 if phase=="probe" else 3300
            arguments={**arguments,"budget_ms":min(remaining,ceiling)}
            self.note("diagnostic_budget",tool=name,phase=phase,budget_ms=arguments["budget_ms"])
        return await super()._call(name,arguments,phase)

    def _candidate_kind(self,candidate):
        return KINDS[candidate["probe"]]

    def _variant(self,candidate):
        return prepare(self.scope.source,candidate)

    def _record(self,candidate,status,reason,line=None,fixed=(),lost=()):
        if status=="supported":
            self.verified={"line":line,"error_type":self._candidate_kind(candidate)}
            self.accepted_topic=self.proposal_topic
        self.note("verification",status=status,reason=reason,line=line,fixed=list(fixed),regressions=list(lost))
        self.observations.append({"tool":"verify_candidate","phase":"derived","status":status,
                                  "reason":reason,"candidate":candidate,"line":line})

    async def verify(self,candidate):
        for choice in (candidate,self.backup):
            if self.verified or self.terminal or len(self.candidates)>=2 or not choice:
                break
            if choice in self.candidates:
                self.note("duplicate_candidate")
                continue
            await self._test_choice(choice)

    async def _test_choice(self,candidate):
        self.candidates.append(candidate)
        self.note("model_result",status="candidate",hypothesis_id=candidate["probe"])
        assignment=self.question.assignment
        ids=[c.id for c in assignment.cases]
        if not self._original("run_assignment_tests"):
            await self.action("run_assignment_tests")
        base=self._original("run_assignment_tests")
        before=case_map(base.get("cases",[]),ids)
        if not before or base.get("status")!="ok" or set(before.values())=={"passed"}:
            self.terminal=True
            return self._record(candidate,"uncertain","no_comparable_failure")
        if candidate["probe"]=="syntax":
            if not self._original("analyze_python_code"):
                await self.action("analyze_python_code")
            line=syntax_line(self._original("analyze_python_code").get("findings",[]),before)
            if line is None:
                return self._record(candidate,"uncertain","syntax_evidence_missing")
            if line!=candidate["line"]:
                self.note("candidate_reanchored",from_line=candidate["line"],to_line=line)
            return self._record(candidate,"supported","syntax_observed",line)
        if "syntax_error" in before.values():
            return self._record(candidate,"uncertain","conflicting_syntax")
        plan=self._variant(candidate)
        if not plan.source or plan.source==self.scope.source:
            return self._record(candidate,"uncertain",plan.reason)
        if plan.source in self.variants:
            return self._record(candidate,"uncertain","duplicate_variant")
        if len(self.actions)>=LIMIT_TOOLS or self.container_cost+len(ids)>MAX_CONTAINERS:
            self.terminal=True
            self.note("error",status="tool_limit")
            return self._record(candidate,"uncertain","verification_budget")
        if plan.line!=candidate["line"]:
            self.note("candidate_reanchored",from_line=candidate["line"],to_line=plan.line)
        self.variants.add(plan.source)
        self.note("isolated_copy",line=plan.line,site=plan.site)
        checked=await self._call("run_assignment_tests",{"assignment_id":assignment.id,
                                  "source":plan.source},phase="probe")
        after=case_map(checked.get("cases",[]),ids) if checked.get("status")=="ok" else {}
        status,reason,fixed,lost=compare(before,after,len({case.stdin for case in assignment.cases}))
        if not after:
            self.terminal=True
        self._record(candidate,status,reason,plan.line,fixed,lost)

    def publish(self,reply):
        if self.verified:
            self.knowledge_prediction=self.accepted_topic
        elif reply:
            # Never publish a model diagnosis as a fact without supporting evidence.
            _,draft=publish_hint(reply,self.question,history=self.history)
            self.note("draft_guard",verdict=draft.status,reason=draft.reason)
            reply="暂不能确定原因，你能选择一个最小输入，比较预期和实际结果，再指出首次出现差异的位置吗？"
        if not self.verified:
            self.knowledge_prediction=self.proposal_topic
        row=super().publish(reply)
        row["verifier"]=VERSION
        return row


async def scheduled(run):
    # Assignment tests already run the submission inside Docker. Do not launch a duplicate first case.
    for tool in ("analyze_python_code","run_assignment_tests"):
        run.note("transition",stage=tool)
        await run.action(tool)
    run.note("transition",stage="hypothesize")
    proposal=await run.ask("plan",PLAN_SCHEMA)
    if proposal and proposal["candidate"]:
        run.note("transition",stage="verify")
        await run.verify(proposal["candidate"])
    run.note("transition",stage="express")
    reply=await run.ask("hint",HINT_SCHEMA)
    return reply["hint"] if reply else None


class MatchedLegacy(VerifiedSession):
    """Same controller, observations, candidates and limits. Only the verifier changes."""
    async def _test_choice(self,candidate):
        # Session.verify registers its own candidate and uses only the R01 line/probe.
        await ResearchSession.verify(self,{k:candidate[k] for k in ("line","probe")})
        self.candidates[-1]=candidate
        if self.verified:
            self.accepted_topic=self.proposal_topic


async def run_verified(group,question,client,model,budget,student,requests,history,*,legacy=False,
                       runtime=False,paired_observation=False,bounded=False):
    if runtime:
        from .runtime_session import RuntimeSession
        session_type=RuntimeSession
    else:
        session_type=MatchedLegacy if legacy else VerifiedSession
    run=session_type(Scope(question,question.incorrect,student,COURSE),client,model,budget,
                        requests=requests,prior_feedback=history,bounded=bounded)
    try:
        async with asyncio.timeout(LIMIT_SECONDS):
            if paired_observation:
                # Both study arms start from identical execution of the original.
                await run.action("run_assignment_tests")
            reply=await (scheduled(run) if group=="deterministic" else react(run))
    except TimeoutError:
        run.note("error",status="deadline")
        reply=None
    return run.publish(reply)
