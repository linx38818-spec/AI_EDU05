"""最终联调的预算边界、两组同口径，以及安全降级显示。"""

import asyncio
import json
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from packages.llm.programming_web import DurableWebBudget
from packages.core.db import Database
from scripts import programming_stage08_live as live
from tests import test_programming_stage07 as baseline


class TestStage08Budget(unittest.TestCase):
    def test_batch_reservation_is_atomic_and_persists(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "budget.sqlite"
            budget = DurableWebBudget(baseline.model_settings(budget="10", calls=6), path)
            self.assertEqual(str(budget.reserve()), "0.03584")
            self.assertEqual(str(budget.reserve_batch(4)), "0.14336")
            self.assertIsNone(budget.reserve_batch(2))
            self.assertIsNone(budget.reserve_batch(0))
            again = DurableWebBudget(baseline.model_settings(budget="10", calls=6), path)
            self.assertEqual(str(again.reserve()), "0.03584")
            self.assertIsNone(again.reserve())

    def test_pair_prebooks_equal_runs_and_keeps_partial_record(self):
        async def synthetic_result(_db, groups, ids, repeats, mode, *, on_run, **kwargs):
            self.assertEqual((tuple(groups), len(ids), repeats, mode), (("deterministic", "react"), 5, 2, "real"))
            self.assertEqual(kwargs["settings"].call_limit, 140)
            self.assertEqual(kwargs["paid_part"], "stage08")
            on_run({"group": "deterministic", "run_id": "synthetic-test-run"})
            raise RuntimeError("测试中断")

        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            settings = baseline.model_settings(budget="10", calls=180)
            budget = DurableWebBudget(settings, path / "budget.sqlite")
            with patch.object(live, "evaluate", AsyncMock(side_effect=synthetic_result)):
                with self.assertRaisesRegex(RuntimeError, "测试中断"):
                    live.run_pair(settings, budget, path)
            row = json.loads((path / "paired-progress.jsonl").read_text())
            self.assertEqual(row["run_id"], "synthetic-test-run")
            self.assertFalse((path / "paired").exists())
            self.assertIsNone(budget.reserve_batch(41))
            self.assertIsNotNone(budget.reserve_batch(40))

    def test_current_alias_requires_version_confirmation(self):
        with patch.dict("os.environ", {"AIEDU05_API_KEY": "synthetic-fixture"}, clear=True):
            with self.assertRaises(ValueError):
                live.configure("DeepSeek-V4.1-Flash-1017")
            cfg = live.configure(live.VERSION)
            self.assertEqual((cfg.model, cfg.currency, str(cfg.budget), cfg.call_limit),
                             ("deepseek-flash", "CNY", "10", 180))

    def test_evaluate_declines_when_only_one_repeat_is_budgeted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "demo.sqlite"
            one_repeat = baseline.model_settings("10", 70)
            with self.assertRaisesRegex(ValueError, "预算不足"):
                asyncio.run(live.evaluate(db, live.GROUPS, live.PILOT, 2, "real",
                                          settings=one_repeat, paid_part="stage08"))
            self.assertFalse(db.exists())

    def test_cli_sandbox_probe_and_paid_entry_points(self):
        with patch("sys.argv", ["live", "docker-check"]), redirect_stdout(StringIO()) as output, patch.object(
                live.DockerSandbox, "from_environment") as executor:
            executor.return_value.run.return_value = SimpleNamespace(status="ok", stdout="stage08-container\n")
            live.main()
            self.assertIn("固定 Docker 探针通过", output.getvalue())
            executor.return_value.run.assert_called_once_with("print('stage08-container')")
            executor.return_value.run.return_value = SimpleNamespace(status="ok", stdout="wrong")
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                live.main()

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with (patch.object(live, "LEDGER_ROOT", folder), patch.object(live, "preflight"),
                  patch.dict("os.environ", {"AIEDU05_API_KEY": "synthetic-fixture"}, clear=True),
                  patch("sys.argv", ["live", "web", "--accept-version", live.VERSION]),
                  patch.object(live, "serve") as serve, redirect_stdout(StringIO())):
                live.main()
                serve.assert_called_once_with(folder / "workbench.sqlite", 18749, deepseek=True)
                with patch("sys.argv", ["live", "pair", "--accept-version", live.VERSION]), patch.object(
                        live, "run_pair", return_value={"summary": {"runs": 0}}) as paired:
                    live.main()
                    self.assertEqual(paired.call_args.args[1].path, folder / "budget.sqlite")
                    self.assertEqual(paired.call_args.args[2], folder)

    def test_receipt_excludes_student_and_raw_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(ValueError):
                live.web_receipt(folder)
            db = Database(f"sqlite:///{folder / 'workbench.sqlite'}")
            db.migrate(verbose=False)
            student = db.execute("INSERT INTO student(sid,name,klass) VALUES(?,?,?)",
                                 ("synthetic", "synthetic-name", "synthetic-class"))
            db.execute("INSERT INTO programming_replay VALUES(?,?,?,?,?,?,?,?,?)", (
                "run", student, "synthetic-class", "sum-inclusive", "deterministic", "raw-omitted",
                '[{"kind":"model_usage","tokens_in":20}]', "uncertain", "2026-12-16"))
            db.execute("INSERT INTO programming_dialogue VALUES(?,?,?,?,?)",
                       ("run", "session", 1, "boundary", "deepseek_fallback"))
            db.close()
            with (patch.object(live, "LEDGER_ROOT", folder), patch("sys.argv", ["live", "web-receipt"]),
                  redirect_stdout(StringIO()) as output):
                live.main()
            content = output.getvalue()
            self.assertNotIn("synthetic-name", content)
            self.assertNotIn("raw-omitted", content)
            self.assertEqual(json.loads(content)["runs"][0]["steps"][0]["tokens_in"], 20)

    def test_valid_pair_delegates_report_and_persists_usage(self):
        async def completed(_db, _groups, _ids, _repeats, _mode, *, on_run, **_kwargs):
            on_run({"group": "react", "usage": [{"tokens_in": 10}]})
            return {"summary": {}}

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            settings = baseline.model_settings("10", 180)
            budget = DurableWebBudget(settings, folder / "budget.sqlite")
            with patch.object(live, "evaluate", completed), patch.object(live, "write_result") as report:
                result = live.run_pair(settings, budget, folder)
                report.assert_called_once_with(folder / "paired", result)
            self.assertEqual(json.loads((folder / "paired-progress.jsonl").read_text())["group"], "react")
