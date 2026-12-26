# AI_EDU05 Programming Tutor Agent

[简体中文](README.md) · English

AI_EDU05 is a graduation project built on [AI_EDU](https://github.com/codesoldier99/AI_EDU). It studies evidence-based debugging guidance for Python learners and compares deterministic orchestration with a ReAct baseline under shared evaluation conditions.

## Features and provenance

| Area | Upstream AI_EDU | AI_EDU05 additions |
| --- | --- | --- |
| Platform | Learner state, knowledge graph, event stream, access controls and model gateway | Programming workflow integrated with those interfaces |
| Tutoring | Questioning and basic AST error patterns | Six MCP tools, Docker-backed testing, verified hypotheses, staged hints and answer-leakage guardrails |
| Application and evaluation | Educational platform and tests | FastAPI learner workbench, role-scoped teacher replay, ReAct baseline, paired evaluation, blind-review export, budgeting and resume |

The MCP service offers static analysis, sandbox execution, assignment testing, read-only learner-state access, error-pattern lookup and course-material search. The defense workbench runs on Python 3.13 with FastAPI, the MCP Python SDK, SQLite, LangGraph and pytest. The isolated Docker image runs Python 3.11. The local demo starts in offline mode.

## Quick start

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r apps/api/requirements-programming.txt -r experiments/ai_edu05/requirements.txt pytest
python scripts/programming_workbench.py
```

Open [the local workbench](http://127.0.0.1:18749/) and use the temporary learner token shown in the terminal. The bundled doubling exercise has two disclosed sample cases. The teacher replay uses a separate token. Enable Docker for dynamic verification.

```sh
python -m pytest -q tests/test_programming_formal_execution.py tests/test_programming_static_analysis.py
python -m apps.mcp.server
```

The MCP process serves stdio clients. See the [architecture](docs/AI_EDU05/SYSTEM_ARCHITECTURE.md), [deployment guide](docs/AI_EDU05/DEPLOYMENT.md), and [engineering verification report](docs/AI_EDU05/GITHUB_ENGINEERING_VERIFICATION.md).

The defense engineering baseline is research commit `c945ce098d58f080cc18674a1c0f62a78996f7d4`. This repository preserves its existing delivery history and includes selected verifier, runtime evidence and workbench source from that baseline. A fictional exercise is provided for the public demo. Formal datasets, human annotations and raw model records are kept in the controlled research workspace. [Release scope](RELEASE_STATUS.md) · [Upstream and third-party notices](NOTICE.md)
