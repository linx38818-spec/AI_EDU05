"""Only fictional inputs. No source execution on the host or external LLM."""
import ast
from tests.base import DBTestCase
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from experiments.ai_edu05.react_baseline import Scope, summarize
from experiments.ai_edu05.stage10.evaluate import classify_diagnosis, main
from experiments.ai_edu05.verified_session import VerifiedSession, run_verified
from packages.agents.programming_tutor import ProgrammingTutor, TutorTrace
from packages.llm.base import LLMResponse
from packages.llm.programming_structured import ModelBudget
from packages.programming.assignments import trace_hint
from packages.programming.docker_sandbox import ExecutionResult
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.verification import KINDS, case_map, compare, prepare, sites, syntax_line


class TestInterventions(unittest.TestCase):
    def test_all_published_sites_parse_and_differ(self):
        sources = [
            "a += b", "a - b", "a * b", "a / b", "a // b", "a % b",
            "x and y", "x or y", "not x", "x[a:b]", "x[i]", "x[len(x)]",
            "input()", "int(x)", "str(x)", "range(n)", "range(a,b,2)",
            "min(x)", "max(x)", "sorted(x)", "sorted(x,reverse=True)", "sum(x)", "len(x)",
            *("a "+op+" b" for op in ("<",">","<=",">=","==","!=","in","not in")),
        ]
        covered = set()
        for source in sources:
            self.assertEqual(sites(source), sites(source))
            for item in sites(source):
                for key in item["options"]:
                    plan = prepare(source, {"line":1,"site":item["site"],"probe":key})
                    self.assertIsNotNone(plan.source, (source,key))
                    self.assertNotEqual(ast.dump(ast.parse(plan.source)), ast.dump(ast.parse(source)))
                    covered.add(key)
        self.assertEqual(set(KINDS)-covered, {"syntax","even_parity","lowercase",
                                             "mutable_default","reverse_slice"})

    def test_ambiguous_wrong_site_legacy_and_bounds(self):
        code = "\nprint((a+b) + c)"
        proposal = {"line":2,"probe":"add_to_mul"}
        self.assertEqual(prepare(code,proposal).reason, "ambiguous_site")
        self.assertEqual(prepare(code,dict(proposal,site=2,line=1)).line,2)
        self.assertIsNone(prepare(code,dict(proposal,site=44)).source)
        self.assertIsNone(prepare(code,dict(proposal,line=5,site=1)).source)
        for invalid in (None,{},dict(proposal,site=True),dict(proposal,patch="print(1)"),
                        dict(proposal,probe="free_patch"),dict(proposal,line=True)):
            self.assertEqual(prepare(code,invalid).reason,"invalid_candidate")
        self.assertEqual(prepare("if :",proposal).reason,"unparseable")
        self.assertEqual(sites("x+y\n"*65),[])
        self.assertEqual(sites("x"*17000),[])
        self.assertEqual(sites("if :"),[])
        self.assertEqual(prepare("a[k]=2\nprint(a[k])",{"line":1,"probe":"dict_default"}).line,2)
        self.assertIsNotNone(prepare("a[::1]",{"line":1,"probe":"reverse_slice"}).source)
        self.assertIsNone(prepare("a[n]",{"line":1,"probe":"toggle_and_or"}).source)
        self.assertEqual([x["signal"] for x in sites("a[len(a)]\nx/0\na==a") if x["signal"]],
                         ["index_at_length","constant_zero_divisor","same_operands"])

    def test_legacy_probes_are_published_and_accepted_at_eligible_sites(self):
        snippets = {
            "mutable_default": "def merge(value, bag={}):\n    return bag.get(value)",
            "dict_default": "inventory = {}\nprint(inventory[sku])",
            "even_parity": "result = value % 2 == 1",
            "reverse_slice": "result = values[::1]",
            "lowercase": "name = input()",
        }
        for probe, source in snippets.items():
            with self.subTest(probe=probe):
                choices = [choice for choice in sites(source) if probe in choice["options"]]
                self.assertEqual(len(choices), 1)
                site = choices[0]
                candidate = {"probe": probe, "line": site["line"], "site": site["site"]}
                variant = prepare(source, candidate)
                self.assertEqual(variant.site, site["site"])
                self.assertNotEqual(ast.dump(ast.parse(variant.source)), ast.dump(ast.parse(source)))
                self.assertIsNone(prepare(source, dict(candidate, site=64)).source)

    def test_differential_evidence(self):
        before={"a":"assertion_failed","b":"runtime_error","c":"passed"}
        full=dict.fromkeys(before,"passed")
        for after,reason in (({},"incomplete_retest"),(before,"no_observed_repair"),
                             (dict(before,a="passed"),"partial_repair"),
                             (dict(full,c="runtime_error"),"regression"),
                             (full,"all_observed_failures_repaired")):
            self.assertEqual(compare(before,after,3)[1],reason)
        self.assertEqual(compare(before,full,1)[1],"weak_suite")
        self.assertEqual(compare(before,dict(full,a="timeout"),3)[0],"uncertain")
        self.assertEqual(case_map([{"id":"a","status":"passed"}]*2,["a","b"]),{})
        self.assertEqual(case_map([],["a"]),{})
        self.assertIsNone(syntax_line([{"line":1,"code":"E000"}],{"1":"runtime_error"}))

    def test_exception_surface_and_hidden_case_protection(self):
        data=SimpleNamespace(status="runtime_error",stderr='File "submission.py", line 5\nKeyError: secret')
        self.assertEqual(trace_hint(data),("KeyError",5))
        data.stderr="secret: foo"
        self.assertEqual(trace_hint(data),(None,None))
        q=JsonQuestionBank().get("sum-inclusive")
        cases=[{"case_id":c.id,"status":"runtime_error","exception_hint":"TypeError","trigger_line":2,
                "stdout":"secret"} for c in q.assignment.cases]
        result=summarize("run_assignment_tests",{"cases":cases},q)
        self.assertNotIn("secret",str(result))
        self.assertEqual(result["cases"][0]["trigger_line"],2)
        cases[-1]=cases[0]
        self.assertEqual(summarize("run_assignment_tests",{"cases":cases},q)["status"],"tool_error")

    def test_candidate_is_not_verified(self):
        row={"candidates":[{"line":4},{"line":3}],"prediction":None,"knowledge_prediction":None}
        classify_diagnosis(row,{"annotation":{"lines":[4],"kind":"runtime","knowledge":["types"]}})
        self.assertTrue(row["verdicts"]["candidate_location"])
        self.assertFalse(row["verdicts"]["verified"] or row["verdicts"]["location_match"])
        with patch("sys.argv",["evaluate","run","--mode","smoke-real","--verifier","r02","--out","unused"]):
            with self.assertRaises(SystemExit):
                main()

    def test_web_syntax_requires_two_witnesses(self):
        class Syntax:
            def run(self,*args):
                return ExecutionResult("syntax_error",1,"","",False,1)
        tutor=ProgrammingTutor(JsonQuestionBank(),Syntax(),probe_run=object())
        trace=TutorTrace()
        result=tutor.plan("sum-inclusive","\nif True:",trace)
        self.assertEqual((result.edited_line,result.reason),(2,"syntax_observed"))


class Scripted:
    def __init__(self, *values):
        self.values=iter(values)

    def complete_sync(self,messages,*,max_tokens):
        if "FORBIDDEN" in messages[-1]["content"]:
            raise AssertionError("gold escaped")
        return LLMResponse(text=json.dumps(next(self.values)),model_name="scripted")


class Client:
    def __init__(self,question,*outcomes):
        self.ids=[c.id for c in question.assignment.cases]
        self.outcomes=iter(outcomes)
        self.sources=[]

    async def call_tool(self,name,args):
        if name=="analyze_python_code":
            data={"diagnostics":[{"rule":"E000","line":2}]} if args["source"]=="\nif True:" else {"diagnostics":[]}
        else:
            self.sources.append(args["source"])
            value=next(self.outcomes)
            if value=="unavailable":
                raise RuntimeError("private")
            data={"cases":[{"case_id":i,"status":value} for i in self.ids]}
        return SimpleNamespace(is_error=False,structured_content=data)


class TestEvidence(DBTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.q=replace(JsonQuestionBank().get("sum-inclusive"),incorrect="n=int(input())\nprint(n-2)",
                       reference="# FORBIDDEN",root_cause="FORBIDDEN")
        self.choice={"line":2,"probe":"sub_to_add"}

    def session(self,*outcomes,question=None):
        q=question or self.q
        return VerifiedSession(Scope(q,q.incorrect,1,"local"),Client(q,*outcomes),None,ModelBudget())

    async def test_backup_and_reanchor(self):
        client=Client(self.q,"assertion_failed","passed")
        model=Scripted({"candidate":{"line":2,"probe":"range_stop"},
                        "backup":dict(self.choice,line=1,site=3),"knowledge_point":"arithmetic"},
                       {"hint":"你能检查运算顺序吗？","knowledge_point":"comparison"})
        row=await run_verified("deterministic",self.q,client,model,ModelBudget(),1,(),[])
        self.assertEqual(row["prediction"],{"line":2,"error_type":"logic"})
        self.assertEqual(row["knowledge_prediction"],"arithmetic")
        self.assertEqual(len(row["candidates"]),2)
        self.assertEqual(client.sources[0],self.q.incorrect)
        self.assertNotEqual(client.sources[-1],self.q.incorrect)
        self.assertTrue(any(step["kind"]=="candidate_reanchored" for step in row["steps"]))

    async def test_syntax_and_conflict(self):
        q=replace(self.q,incorrect="\nif True:")
        run=self.session("syntax_error",question=q)
        await run.verify({"line":1,"probe":"syntax"})
        self.assertEqual(run.verified["line"],2)
        for outcome,choice,reason in [
            ("syntax_error",self.choice,"conflicting_syntax"),
            ("assertion_failed",{"line":1,"probe":"syntax"},"syntax_evidence_missing"),
            ("unavailable",self.choice,"no_comparable_failure"),
            ("timeout",self.choice,"no_comparable_failure"),
            ("passed",self.choice,"no_comparable_failure")]:
            run=self.session(outcome)
            await run.verify(choice)
            self.assertIsNone(run.verified)
            self.assertEqual(run.steps[-1]["reason"],reason)

    async def test_retry_caps_and_dedup(self):
        run=self.session("assertion_failed","assertion_failed")
        await run.action("run_assignment_tests")
        await run.action("run_assignment_tests")
        await run.verify(self.choice)
        await run.verify(self.choice)
        await run.verify(dict(self.choice,site=3))
        self.assertEqual(len(run.client.sources),2)
        self.assertIsNone(run.verified)
        self.assertEqual(run.steps[-1]["reason"],"duplicate_variant")
        run=self.session("assertion_failed")
        run.container_cost=14
        await run.verify(self.choice)
        self.assertEqual(run.steps[-1]["reason"],"verification_budget")
        run=self.session("assertion_failed","memory_limit")
        await run.verify(self.choice)
        self.assertTrue(run.terminal)
        self.assertEqual(run.steps[-1]["reason"],"incomplete_retest")

    async def test_react_autonomy_and_unsafe_claim(self):
        model=Scripted({"tool":"verify_candidate","candidate":self.choice},{"hint":"答案确定是加法。"})
        row=await run_verified("react",self.q,Client(self.q,"runtime_error","assertion_failed"),
                               model,ModelBudget(),1,(),[])
        self.assertIsNone(row["prediction"])
        self.assertNotIn("加法",row["feedback"])
        self.assertEqual(row["tool_order"],["run_assignment_tests","run_assignment_tests:probe"])


class TestSplit(unittest.TestCase):
    def test_rejects_relabelled_history(self):
        from experiments.ai_edu05.holdout_audit import audit_split, skeleton
        old={"id":"past","family":"a","source":"y=x+1",
             "provenance":{"origin":"fixture","kind":"public_benchmark","original_id":"one"}}
        self.assertEqual(skeleton("x +"),skeleton("a +"))
        report=audit_split([old],[dict(old,id="next",source="a=b+3",kind="logic")])
        self.assertFalse(report["frozen"])
        self.assertEqual(set(report["flagged"]["next"]),{"family_overlap_or_missing","source_overlap_or_missing",
                         "incomplete_public_provenance","human_review_pending","same_structure_or_empty"})
        with self.assertRaises(ValueError):
            audit_split([old],[old,old])
        sample=dict(old,id="h",family="fresh",source="print(3)",kind="runtime",
                    provenance={"origin":"new","kind":"constructed_assisted","original_id":"two"},
                    review="approved_human",review_receipt="unit-fixture")
        result=audit_split([old],[sample])
        self.assertEqual(result["unflagged_by_type"],{"runtime":1})
        self.assertFalse(result["mechanical_minimum"])
