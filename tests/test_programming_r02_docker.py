"""Mechanism tests: fixed, deliberately supplied interventions, never model accuracy."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.ai_edu05.compare import SID, COURSE, _initial_db
from experiments.ai_edu05.react_baseline import Scope, local_stdio
from experiments.ai_edu05.stage10.evaluate import _question
from experiments.ai_edu05.verified_session import VerifiedSession, MatchedLegacy
from packages.llm.programming_structured import ModelBudget
from packages.programming.verification import sites


# Separate partitions. Cases and probes are test vectors, not a predictor or formal data.
DEV = [
    ("dev-stamp", "打印输入单词的最后一个字符", "s=input()\nprint(s[len(s)])",
     "print(input()[-1])", [("ink","k"),("z","z")], "length_index"),
    ("dev-gain", "把工时换成分钟", "h=int(input())\nprint(h+60)",
     "print(int(input())*60)", [("0","0"),("3","180")], "add_to_mul"),
    ("dev-window", "返回最前面的两个字符", "p=input()\nprint(p[:1])",
     "print(input()[:2])",[("k","k"),("open","op")], "stop_more"),
    ("dev-unit", "输入整数并输出它的后继", "n=input()\nprint(n+1)",
     "print(int(input())+1)", [("4","5"),("-2","-1")], "int_input"),
]
VALIDATION = [
    ("val-badge", "满五次时输出 True，其他输出 False", "k=int(input())\nprint(k>5)",
     "print(int(input())>=5)",[("5","True"),("4","False"),("6","True")],"inclusive_threshold"),
    ("val-join", "正数且小于十才输出 True", "a=int(input())\nprint(a>0 or a<10)",
     "print(0<int(input())<10)", [("0","False"),("1","True"),("10","False")],"toggle_and_or"),
    ("val-plants", "输出一组整数中最小的量", "v=list(map(int,input().split()))\nprint(max(v))",
     "print(min(map(int,input().split())))", [("5 2 6","2"),("-7","-7")],"max_min"),
    ("val-angle", "原样输出输入的整数", "angle=int(input())\nprint(angle",
     "print(int(input()))",[("90","90"),("1","1")],"syntax"),
]


@unittest.skipUnless(os.getenv("AIEDU05_RUN_DOCKER_TESTS")=="1","real local Docker required")
class Mechanisms(unittest.TestCase):
    def test_separate_partitions_and_interventions(self):
        asyncio.run(self.exercise())

    async def exercise(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            catalog=folder/"catalog"
            catalog.mkdir()
            prepared=[]
            for ident,task,source,reference,cases,key in DEV+VALIDATION:
                question=_question({"id":ident,"title":ident,"source":source,"statement":task,
                                    "input_spec":"一行","output_spec":"一行"},
                                   {"reference":reference,"cases":[{"id":f"p{i}","stdin":x+"\n","stdout":y+"\n"}
                                                                  for i,(x,y) in enumerate(cases)]},catalog)
                prepared.append((question,key))
            db,student=_initial_db(folder/"fixture.sqlite",[q for q,_ in prepared])
            try:
                async with local_stdio(db.path,f"student:{SID}",COURSE,assignments_dir=catalog) as client:
                    for index,(q,key) in enumerate(prepared):
                        check=await client.call_tool("run_assignment_tests",{
                            "assignment_id":q.assignment.id,"source":q.reference})
                        self.assertFalse(check.is_error)
                        self.assertEqual(check.structured_content["passed"],len(q.assignment.cases))
                        possible=[s for s in sites(q.incorrect) if key in s["options"]]
                        candidate={"probe":key,"line":2 if key=="syntax" else possible[0]["line"]}
                        order=(MatchedLegacy,VerifiedSession) if index%2==0 else (VerifiedSession,MatchedLegacy)
                        for verifier in order:
                            run=verifier(Scope(q,q.incorrect,student,COURSE),client,None,ModelBudget())
                            await run.action("analyze_python_code")
                            await run.verify(candidate)
                            print("MECHANISM",json.dumps({"fixture":q.assignment.id,"arm":verifier.__name__,
                                  "model":"none_supplied_probe","candidate":candidate,"supported":bool(run.verified),
                                  "ms":run.elapsed(),"actions":run.actions,"evidence":run.steps}),flush=True)
                            self.assertTrue(any(c["status"]!="passed" for c in
                                                run._original("run_assignment_tests")["cases"]))
                            if verifier is VerifiedSession:
                                self.assertTrue(run.verified,q.assignment.id)
                        self.assertEqual(db.scalar("SELECT COUNT(*) FROM mastery_state"),0)
            finally:
                db.close()
