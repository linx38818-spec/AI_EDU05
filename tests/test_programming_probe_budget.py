"""Bounded probes cannot convert partial execution into successful verification."""
import subprocess
import unittest
from unittest.mock import patch

from packages.programming.assignments import Assignment,AssignmentCase,run_tests
from packages.programming.docker_sandbox import DockerSandbox,ExecutionBudgetExpired,ExecutionResult
from packages.programming.verification import case_map


class TestProbeBudget(unittest.TestCase):
    def setUp(self):
        self.assignment=Assignment("probe","fixture",tuple(
            AssignmentCase(f"p{i}",str(i),"ok") for i in range(4)))

    def test_resource_failure_skips_other_cases(self):
        for status in ("timeout","output_limit","memory_limit","budget_exhausted"):
            with self.subTest(status=status):
                class Fake:
                    calls=0

                    def run(self,source,stdin,*,deadline):
                        self.calls+=1
                        assert deadline>0
                        return ExecutionResult(status,None,"","",False,0)
                executor=Fake()
                result=run_tests(executor,self.assignment,"print('ok')",budget_ms=1200)
                self.assertEqual(executor.calls,1)
                self.assertEqual([c.status for c in result.cases],[status,*["not_run_budget"]*3])
                self.assertEqual(result.evidence_count,1)
                self.assertEqual(case_map([dict(id=c.case_id,status=c.status) for c in result.cases],
                                          [c.id for c in self.assignment.cases]),{})

    def test_timeout_during_create_still_cleans_up(self):
        engine=DockerSandbox("docker","/tmp/d.sock","sha256:"+"1"*64)
        reply=subprocess.CompletedProcess([],0,b"",b"")
        with patch.object(engine,"_verify_engine"),patch.object(engine,"_control",
                side_effect=[ExecutionBudgetExpired,reply]) as api:
            status=engine.run("pass",deadline=10**10).status
        self.assertEqual(status,"budget_exhausted")
        self.assertEqual(api.call_args.args[:2],("rm","--force"))
        self.assertNotIn("deadline",api.call_args.kwargs)

    def test_normal_assertion_failure_does_not_drop_cases(self):
        class Fake:
            calls=0

            def run(self,source,stdin,*,deadline):
                self.calls+=1
                return ExecutionResult("ok",0,"wrong","",False,1)
        executor=Fake()
        result=run_tests(executor,self.assignment,"pass",budget_ms=2500)
        self.assertEqual(executor.calls,4)
        self.assertEqual(result.evidence_count,4)
        self.assertEqual({c.status for c in result.cases},{"assertion_failed"})

    def test_reject_bad_budget(self):
        for budget in (249,4001,True,2.0):
            with self.assertRaises(ValueError):
                run_tests(None,self.assignment,"pass",budget_ms=budget)
