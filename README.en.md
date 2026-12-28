# AI_EDU05 Programming Tutor Agent

[简体中文](README.md) · English

AI_EDU05 is a graduation project based on [AI_EDU](https://github.com/codesoldier99/AI_EDU). It compares deterministic orchestration and ReAct for evidence-based Python tutoring under shared evaluation conditions.

| Area | Upstream AI_EDU | AI_EDU05 additions |
| --- | --- | --- |
| Platform | Learner state, graph, event stream, access control and model gateway | Programming tutoring integrated with those interfaces |
| Tutoring | Questioning and AST error patterns | Six MCP tools, Docker tests, hypothesis verification, staged hints and leakage guardrails |
| Application and research | Teaching applications and tests | FastAPI learner workbench, teacher replay, paired evaluation, blind-review export, budgeting and resume |

## Install and run

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python scripts/programming_workbench.py
```

Open [the local workbench](http://127.0.0.1:18749/). Enter the temporary learner token and choose the exercise that adds the integers from 1 to n. Submit the prefilled example. Open teacher replay with the separate teacher token. The default mode uses an offline model and a temporary database. A dedicated Docker engine enables dynamic verification.

## Tests and extension demo

```sh
python -m unittest discover -s tests -t tests -v
python -m pytest -ra
python -m experiments.ai_edu05.stage11.defense_tool
python -m pytest -q tests/test_programming_data_and_rules.py -k old_client
```

Run from the repository root. pytest also collects function-based tests. Docker tests need the approved test engine and `AIEDU05_RUN_DOCKER_TESTS=1`. Set `AIEDU05_RUN_LOOPBACK=1` for the optional structured-model HTTP test. The front-end logic test needs Node.js. See the [Chinese README](README.md) for all six MCP tools, the [deployment guide](docs/AI_EDU05/DEPLOYMENT.md) for Docker and DeepSeek configuration, and the [verification report](docs/AI_EDU05/GITHUB_ENGINEERING_VERIFICATION.md) for the tested scope.

## Version and data

The defense and R02 engineering baseline is research commit `c945ce098d58f080cc18674a1c0f62a78996f7d4`. The public code snapshot is `c76b7f5e06ab7db4ab93be3683ca590b5cabe917`. The final documentation commit is identified by [`ai-edu05-final-c945ce0`](https://github.com/linx38818-spec/AI_EDU05/tree/ai-edu05-final-c945ce0). Public course materials, questions, and guardrail examples are synthetic fixtures. The controlled research archive holds the formal data and raw records. See [the release mapping](RELEASE_STATUS.md), [architecture](docs/AI_EDU05/SYSTEM_ARCHITECTURE.md) and [upstream notices](NOTICE.md).


### Public test matrix

| Setup | Passed | Skipped |
| --- | ---: | ---: |
| Default unittest | 451 | 13 |
| unittest with dedicated Docker and optional local HTTP check | 464 | 0 |
| Default pytest | 475 | 13 |
| pytest with dedicated Docker and optional local HTTP check | 488 | 0 |

All four runs had no failures or errors. The separate research-baseline unittest suite collected 483 tests, with 479 passing and 4 DAC-3D adapter skips. The public suite omits 19 upstream knowledge-point matching tests and replaces three real-exam tests with equivalent synthetic-paper tests. [Core file SHA-256 evidence and verification](docs/AI_EDU05/core-integrity/README.md)
