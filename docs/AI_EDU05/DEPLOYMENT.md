# 安装、启动与部署 / Setup and deployment

## Local offline workbench

Use Python 3.13 for the workbench and install the dependencies listed in the [project README](../../README.en.md). Start `python scripts/programming_workbench.py` from the repository root. The process binds to `127.0.0.1:18749` and prints two temporary role tokens. The SQLite demo database is temporary by default. With `--database /path/to/local-demo`, the workbench stores its demo database in that directory.

The bundled `delivery-demo-double` exercise has two disclosed examples. The demo opens without a model key. The runtime never executes learner submissions directly on the host.

## Docker-backed verification

Use a Docker engine approved for isolated execution and configure the sandbox endpoint locally. Build the bundled image and use the exact local image ID.

```sh
# Set this to the Unix socket of the dedicated Docker engine.
export AIEDU05_DOCKER_SOCKET='/path/to/approved/docker.sock'
docker --host "unix://$AIEDU05_DOCKER_SOCKET" build -t aiedu05-sandbox:local deploy/programming-sandbox
export AIEDU05_DOCKER_IMAGE="$(docker --host "unix://$AIEDU05_DOCKER_SOCKET" image inspect --format '{{.Id}}' aiedu05-sandbox:local)"
export AIEDU05_DOCKER_ENABLED=1
python scripts/programming_workbench.py
```

On a host without the configured runtime, use the static/offline demonstration. For a school deployment, configure approved identity integration, network isolation, local data storage and consent controls before admitting real learner data. The local role tokens are intended for the loopback demo.

## Evaluation and records

The formal evaluator lives in `experiments/ai_edu05/stage10/evaluate.py`. The entry point `scripts/aiedu05-formal-experiment.command` checks the frozen data hash and documented authorization before enabling paid execution. The script accepts local Python and Docker settings through `AIEDU05_STUDY_PYTHON` and `AIEDU05_ENGINE_ENV`. Keep approved formal datasets, labels, hidden cases, API keys and evidence in the controlled environment. The included research protocol describes the permitted setup and how paired results are reproduced.

```sh
python -m pytest -q tests/test_programming_formal_execution.py tests/test_programming_static_analysis.py
python -m apps.mcp.server
```
