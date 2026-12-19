"""已授权的 10 CNY DeepSeek 预实验，从配置密钥的终端运行。"""

import argparse
import asyncio
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile

from packages.core.config import ROOT
from packages.llm.programming_structured import (
    MAX_INPUT_RESERVE, MAX_OUTPUT, MAX_PER_RUN, ModelSettings, money,
)

from .evaluate import GROUPS, PILOT, evaluate, write_result
from .experiment_agents import CONTROL_VERSION


PILOT_ROOT = ROOT / "docs/AI_EDU05/evidence/stage06/real-pilot"
PAID_LIMIT = Decimal("10")
PARTS = {"smoke": PILOT[:1], "retry": PILOT[:1], "preflight": PILOT[:1], "final-check": PILOT[:1], "remaining": PILOT[1:]}


def approved_settings(part):
    settings = ModelSettings.from_env(str(PAID_LIMIT), len(GROUPS) * len(PARTS[part]) * MAX_PER_RUN)
    if (settings.endpoint != "https://api.deepseek.com" or settings.model != "deepseek-flash"
            or settings.version != "DeepSeek-V4.1-Flash-1017" or settings.currency != "CNY"
            or settings.input_price != 2 or settings.output_price != 8):
        raise ValueError("DeepSeek 地址、模型版本、CNY 或高峰报价与授权不符")
    return settings


def smoke_passed(result):
    rows = result.get("runs", [])
    return (len(rows) == 2 and {row["group"] for row in rows} == set(GROUPS)
            and all(row["assignment"] == PILOT[0] and row["prediction"] is not None
                    and "run_assignment_tests" in row["tool_order"]
                    and "run_assignment_tests:probe" in row["tool_order"]
                    and any(call["status"] == "ok" and call["usage_known"] for call in row["usage"])
                    for row in rows))


def _gate(root, part, settings):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    reserved = settings.cost(MAX_INPUT_RESERVE, MAX_OUTPUT) * settings.call_limit
    prior_fingerprint = None
    previous_reserved = Decimal(0)
    if part in {"retry", "preflight", "final-check", "remaining"}:
        prior_part = {"retry": "smoke", "preflight": "retry", "final-check": "preflight", "remaining": "final-check"}[part]
        if part == "remaining":
            prior_part = next((step for step in ("final-check", "preflight", "retry", "smoke")
                               if (root / f"{step}.reservation.json").exists()), "smoke")
        prior = json.loads((root / prior_part / "result.json").read_text(encoding="utf8"))
        if part in {"retry", "preflight", "final-check"} and smoke_passed(prior):
            raise ValueError("第一题原运行已通过")
        if part == "remaining" and not smoke_passed(prior):
            raise ValueError("第一题两组尚未都完成验证")
        prior_config = prior["configuration"]
        if (prior_config["mode"] != "real" or prior_config["model"] != settings.model
                or prior_config["version"] != settings.version or prior_config["thinking"] != "disabled"):
            raise ValueError("第一题结果与批准的模型配置不符")
        if part == "remaining" and prior_config.get("control_version") != CONTROL_VERSION:
            raise ValueError("第一题与剩余题的控制版本须一致")
        for step in ("smoke", "retry", "preflight", "final-check"):
            ledger_path = root / f"{step}.reservation.json"
            if ledger_path.is_file():
                previous_reserved += money(json.loads(ledger_path.read_text())["reserved_cny"])
        fingerprint = prior_config.get("provider_fingerprint")
        if not fingerprint:
            raise ValueError("第一题缺少模型标识")
        if part == "remaining":
            prior_fingerprint = tuple(fingerprint)
    if previous_reserved + reserved > PAID_LIMIT or (root / part).exists():
        raise ValueError("本阶段已运行或超出总预算")
    with (root / f"{part}.reservation.json").open("x", encoding="utf8") as ledger:
        json.dump({"phase": part, "reserved_cny": str(reserved), "call_limit": settings.call_limit,
                   "campaign_reserved_cny": str(previous_reserved + reserved)}, ledger, indent=2)
        ledger.flush()
        os.fsync(ledger.fileno())
    return prior_fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", choices=(*PARTS, "continue", "finish"))
    args = parser.parse_args()
    def execute(part):
        settings = approved_settings(part)
        if os.getenv("AIEDU05_DOCKER_ENABLED") != "1" or not Path(os.getenv("AIEDU05_DOCKER_SOCKET", "")).is_socket():
            raise ValueError("请先连接经验证的本地 Docker")
        fingerprint = _gate(PILOT_ROOT, part, settings)
        with tempfile.TemporaryDirectory(prefix="aiedu05-real-") as temp:
            result = asyncio.run(evaluate(
                Path(temp) / "demo.sqlite", GROUPS, PARTS[part], 1, "real", settings=settings,
                paid_part=part, prior_fingerprint=fingerprint,
            ))
        write_result(PILOT_ROOT / part, result)
        passed = smoke_passed(result) if part != "remaining" else None
        print(json.dumps({"part": part, "summary": result["summary"], "can_continue": passed},
                         ensure_ascii=False, indent=2), flush=True)
        return passed

    try:
        if args.part in {"continue", "finish"}:
            if execute("preflight" if args.part == "continue" else "final-check"):
                execute("remaining")
        else:
            execute(args.part)
    except FileExistsError:
        parser.error("本阶段已有预算记录，请复核原运行，勿重跑付费请求")
    except FileNotFoundError:
        parser.error("缺少第一题的实测结果")
    except ValueError as issue:
        parser.error(str(issue))


if __name__ == "__main__":
    main()
