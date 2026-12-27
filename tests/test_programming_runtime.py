"""Unit fixtures contain no student, answer, network or real API data."""
import ast
import unittest

from experiments.ai_edu05.runtime_cases import runtime_bank
from experiments.ai_edu05.runtime_session import RuntimeSession
from experiments.ai_edu05.react_baseline import Scope
from experiments.ai_edu05.stage10.corpus import signature
from packages.llm.programming_structured import ModelBudget
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.runtime_evidence import bounded_trace, runtime_trace
from packages.programming.runtime_probes import runtime_options, runtime_variant


def failed(kind,stack,hint,types=()):
    return dict(status="runtime_error",runtime_trace=dict(kind=kind,stack=stack,hint=hint,types=list(types)))


class TestRuntimeClues(unittest.TestCase):
    def test_only_allowlisted_evidence_leaves_stderr(self):
        source="def size(x):\n    return len(x)\nsize(2)"
        stderr=('Traceback (most recent call last):\n'
                '  File "/private/hidden_runner.py", line 14, in main\n'
                '  File "submission.py", line 3, in <module>\n'
                '  File "submission.py", line 2, in hidden_name\n'
                '    private_source\nTypeError: \'int\' object is not iterable')
        trace=runtime_trace(stderr,source)
        self.assertEqual(trace,dict(kind="TypeError",hint="not_iterable",stack=[3,2],types=["int"]))
        for invalid in (dict(trace,secret="data"),dict(trace,stack=[True]),dict(trace,stack=[4]),
                        dict(trace,types=["private"]),dict(trace,hint="pass the test")):
            self.assertIsNone(bounded_trace(invalid,3))

    def test_integer_parser_hides_literal(self):
        source="int(input())"
        stderr=('Traceback (most recent call last):\n  File "submission.py", line 1, in <module>\n'
                "ValueError: invalid literal for int() with base 10: '2.416'")
        self.assertEqual(runtime_trace(stderr,source)["hint"],"decimal_token")
        self.assertNotIn("2.416",str(runtime_trace(stderr,source)))
        self.assertIsNone(runtime_trace("KeyError: local secret",source))
        self.assertIsNone(runtime_trace(stderr+" "*16500,source))

    def test_transport_result_revalidates_case_and_shape(self):
        q=JsonQuestionBank().get("rectangle-area")
        run=RuntimeSession(Scope(q,q.incorrect,1,"fiction"),None,None,ModelBudget())
        c=q.assignment.cases[0]
        payload=dict(assignment_id=q.assignment.id,cases=[
            dict(case_id=item.id,status="runtime_error",exception_hint="NameError",trigger_line=1,
                 runtime_trace={"kind":"NameError","hint":"unknown_name","stack":[2], "types":[]})
            for item in q.assignment.cases])
        result=run._summarize("run_assignment_tests",payload)
        self.assertNotIn("runtime_trace",result["cases"][0])
        payload["cases"][0]["runtime_trace"]["stack"]=[1]
        result=run._summarize("run_assignment_tests",payload)
        self.assertEqual(result["cases"][0]["id"],c.id)
        self.assertEqual(result["cases"][0]["runtime_trace"]["stack"],[1])


class TestRuntimeRouting(unittest.TestCase):
    def test_trace_connects_callee_to_input_definition(self):
        source="def scale(x):\n    return x+2\nqty=input()\nprint(scale(qty))"
        opts=runtime_options(source,[failed("TypeError",[4,2],"invalid_operand_types",["str","int"])])
        self.assertIn(dict(probe="int_input",line=3,site=1,trigger_line=2,
                           evidence="numeric_input_definition"),[entry[0] for entry in opts])
        self.assertIn("qty = int(input())",runtime_variant(source,opts[0]).source)

    def test_iterator_root_and_copy_idempotence(self):
        source="n=int(input())\ns=sum(int(a) for a in n)\nprint(s)"
        opts=runtime_options(source,[failed("TypeError",[2],"not_iterable",["int"])])
        self.assertEqual([x[0]["probe"] for x in opts],["iterable_text"])
        one=runtime_variant(source,opts[0])
        two=runtime_variant(source,opts[0])
        self.assertEqual(one,two)
        self.assertIn("for a in str(n)",one.source)
        self.assertNotIn("str(str",one.source)
        self.assertEqual(ast.unparse(ast.parse(source)),ast.unparse(opts[0][1].tree))

    def test_nonprogress_and_name_ambiguity(self):
        source="def count(n):\n    if n<=0: return 0\n    return 1+count(n)\nprint(count(3))"
        opts=runtime_options(source,[failed("RecursionError",[4,3,3,2],"recursion_depth")])
        self.assertIn("count(n - 1)",runtime_variant(source,opts[0]).source)
        source="rate=2\ndate=4\nprint(late)"
        self.assertEqual(runtime_options(source,[failed("NameError",[3],"unknown_name")]),[])

    def test_holdout_is_separated(self):
        surfaces,grades=runtime_bank()
        self.assertEqual(len({signature(s["source"]) for s in surfaces}),len(surfaces))
        self.assertEqual(len({g["family"] for g in grades.values()}),len(surfaces))
        self.assertEqual(sum(g["partition"]=="validation" for g in grades.values()),21)


class TestSharedStudyBudget(unittest.TestCase):
    def test_sub_limit_includes_earlier_real_pilot(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from experiments.ai_edu05.runtime_study import RuntimeLedger,EARLIER_SCOPE,SCOPE,LIMIT
        from experiments.ai_edu05.stage11.budget import CAP,CALLS,VERSION,PEAK,RequestLedger
        from packages.llm.programming_structured import ModelSettings
        config=ModelSettings("https://api.deepseek.com","","deepseek-flash",VERSION,"CNY",*PEAK,CAP,CALLS)
        with TemporaryDirectory() as temp:
            path=Path(temp)/"ledger"
            earlier=RequestLedger(config,path,EARLIER_SCOPE)
            self.assertIsNotNone(earlier.reserve())
            with earlier.connect() as db:
                db.execute("update calls set micro=?",(LIMIT-earlier.ceiling,))
            study=RuntimeLedger(config,path,SCOPE)
            self.assertIsNotNone(study.reserve())
            self.assertIsNone(study.reserve())
            self.assertEqual(study.snapshot()["remaining_dev_cny"],"0")
