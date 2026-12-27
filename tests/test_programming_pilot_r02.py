from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

from experiments.ai_edu05 import pilot_r02 as p
from experiments.ai_edu05.pilot_report import probes,price
from experiments.ai_edu05.stage10.evaluate import TOPICS


class TestDevelopmentPilot(unittest.TestCase):
    def test_order_and_surface(self):
        tasks,labels,plan=p.inputs()
        self.assertEqual(len({tuple(item.values()) for item in plan}),92)
        self.assertEqual(Counter(r["phase"] for r in plan),dict(smoke=12,dev20=80))
        self.assertEqual(set(Counter((r["agent"],r["verifier"]) for r in plan).values()),{23})
        self.assertEqual(Counter(labels[t["id"]]["annotation"]["kind"] for t in tasks[3:]),
                         dict(runtime=5,logic=5,syntax=5,boundary=5))
        for t in tasks:
            self.assertEqual(set(t),p.PUBLIC_KEYS)
            self.assertIn(labels[t["id"]]["annotation"]["knowledge"][0],TOPICS)
        for offset in range(4):
            self.assertEqual(len(Counter((r["agent"],r["verifier"]) for r in plan[12+offset::4])),4)

    def test_gate(self):
        rows=[dict(r,tool_order=["run_assignment_tests"],usage=[dict(status="ok",usage_known=True)],
                   verdicts=dict(verified=True),failures=[]) for r in p.inputs()[2][:12]]
        self.assertTrue(p.smoke_ok(rows))
        self.assertFalse(p.smoke_ok(rows[:11]))
        for r in rows:
            if r["agent"]=="react" and r["verifier"]=="new":
                r["verdicts"]["verified"]=False
        self.assertFalse(p.smoke_ok(rows))

    def test_caps_and_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            config=p.ModelSettings("https://api.deepseek.com","","deepseek-flash",p.VERSION,"CNY",*p.PEAK,p.CAP,p.CALLS)
            path=Path(d)/"ledger"
            b=p.PilotLedger(config,path,p.SCOPE)
            self.assertIsNotNone(b.reserve())
            with b.connect() as db:
                db.execute("update calls set micro=?",(p.LIMIT-b.ceiling,))
            self.assertIsNotNone(b.reserve())
            self.assertIsNone(p.PilotLedger(config,path,p.SCOPE).reserve())
            with b.connect() as db:
                db.execute("update calls set scope='previous', micro=25000000")
            self.assertIsNone(b.reserve())

    def test_resume(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)
            task=p.inputs()[2][0]
            p.save(path/"active.json",dict(run_id="first"))
            with self.assertRaises(RuntimeError):
                p.resume(path,[task],"a")
            p.append(path/"runs.jsonl",dict(**task,stamp="a",run_id="first"))
            self.assertEqual(len(p.resume(path,[task],"a")),1)
            with self.assertRaises(RuntimeError):
                p.resume(path,[task],"b")

    def test_evidence(self):
        trace=[dict(kind="model_result",hypothesis_id="index_prev"),dict(kind="isolated_copy"),
               dict(kind="verification",status="uncertain",reason="partial_repair"),
               dict(kind="model_result",hypothesis_id="syntax"),
               dict(kind="verification",status="supported",reason="syntax_observed")]
        self.assertEqual([(p["applied"],p["supported"]) for p in probes(dict(steps=trace))],
                         [(True,False),(True,True)])

    def test_billing(self):
        event=dict(event="response",recorded_at="2026-12-20T06:00:00+00:00",
                   body_text=json.dumps(dict(usage=dict(prompt_tokens=101,prompt_cache_hit_tokens=100,
                   prompt_cache_miss_tokens=1,completion_tokens=2))))
        self.assertEqual(str(price(event)),"0.000011")
        event["body_text"]="{}"
        self.assertIsNone(price(event))
