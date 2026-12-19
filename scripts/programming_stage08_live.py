"""第八阶段联调入口。同一账本覆盖网页与五题两轮配对。"""

import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.ai_edu05.evaluate import GROUPS, PILOT, evaluate, write_result
from packages.core.db import Database, loads
from packages.core.config import ROOT
from packages.llm.programming_structured import ModelSettings
from packages.llm.programming_web import DurableWebBudget
from packages.programming.docker_sandbox import DockerSandbox, SandboxUnavailable
from scripts.programming_workbench import serve


VERSION = "DeepSeek-V4.1-Flash-1214"
MODEL = "deepseek-flash"
LEDGER_ROOT = ROOT / "var" / "stage08-live"
TOTAL_CALLS = 180
PAIRED_CALLS = 140


def configure(accepted_version):
    if accepted_version != VERSION:
        raise ValueError("请先核对并显式确认本轮官方模型版本。")
    os.environ.update(AIEDU05_BASE_URL="https://api.deepseek.com", AIEDU05_MODEL=MODEL,
                      AIEDU05_MODEL_VERSION=VERSION, AIEDU05_CURRENCY="CNY",
                      AIEDU05_INPUT_PRICE_PER_M="2", AIEDU05_OUTPUT_PRICE_PER_M="8",
                      AIEDU05_WEB_APPROVED_BUDGET="10", AIEDU05_WEB_CALL_LIMIT=str(TOTAL_CALLS),
                      AIEDU05_WEB_LEDGER=str(LEDGER_ROOT / "budget.sqlite"),
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    return ModelSettings.from_env("10", TOTAL_CALLS)


def preflight():
    result = DockerSandbox.from_environment().run("print('stage08-container')")
    if result.status != "ok" or result.stdout != "stage08-container\n":
        raise SandboxUnavailable("固定容器探针未通过。")


def run_pair(settings, budget, folder):
    # 检查真实框架依赖后再登记额度。
    from langgraph.graph import StateGraph  # noqa: F401

    paired = folder / "paired"
    if paired.exists():
        raise ValueError("配对结果已存在。请核对原始记录。")
    with (folder / "paired-progress.jsonl").open("x", encoding="utf-8") as progress:
        charge = budget.reserve_batch(PAIRED_CALLS)
        if charge is None:
            raise ValueError("剩余预算或请求数不足以完整覆盖两组配对。")

        def preserve(row):
            progress.write(json.dumps(row, ensure_ascii=False) + "\n")
            progress.flush()
            os.fsync(progress.fileno())

        result = asyncio.run(evaluate(
            folder / "pilot-demo.sqlite", GROUPS, PILOT, 2, "real",
            settings=replace(settings, budget=charge, call_limit=PAIRED_CALLS),
            paid_part="stage08", on_run=preserve,
        ))
        write_result(paired, result)
    return result


def web_receipt(folder):
    """导出投影后的证据，不读取提交源码、身份字段或密钥。"""
    path = folder / "workbench.sqlite"
    if not path.is_file():
        raise ValueError("缺少工作台运行数据库。")
    db = Database(f"sqlite:///{path}", read_only=True)
    try:
        rows = db.query("SELECT r.run_id,r.assignment_id,r.outcome,r.steps,d.session_id,d.turn,d.mode"
                        " FROM programming_dialogue d JOIN programming_replay r ON r.run_id=d.run_id"
                        " ORDER BY r.created_at,d.session_id,d.turn")
        for row in rows:
            row["steps"] = loads(row["steps"], [])
        return {"data_origin": "synthetic_development", "runs": rows}
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("web", "pair", "docker-check", "web-receipt"))
    parser.add_argument("--accept-version")
    parser.add_argument("--port", type=int, default=18749)
    args = parser.parse_args()
    try:
        if not 1024 <= args.port <= 65535:
            raise ValueError("端口超出范围。")
        if args.mode == "web-receipt":
            print(json.dumps(web_receipt(LEDGER_ROOT), indent=2, ensure_ascii=False))
            return
        preflight()
        if args.mode == "docker-check":
            print("固定 Docker 探针通过。")
            return
        settings = configure(args.accept_version)
        LEDGER_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        print(f"限额 CNY {settings.budget} · {VERSION} · 最多 {TOTAL_CALLS} 次请求", flush=True)
        if args.mode == "web":
            serve(LEDGER_ROOT / "workbench.sqlite", args.port, deepseek=True)
            return
        budget = DurableWebBudget(settings, LEDGER_ROOT / "budget.sqlite")
        result = run_pair(settings, budget, LEDGER_ROOT)
        print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    except (ValueError, OSError, ImportError, sqlite3.Error, SandboxUnavailable) as exc:
        parser.exit(1, f"联调暂停。{exc}\n")


if __name__ == "__main__":
    main()
