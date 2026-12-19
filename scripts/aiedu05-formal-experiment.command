#!/bin/zsh
set -euo pipefail
set +x
umask 077

if (( $# < 3 || $# > 4 )); then
  print -u2 '用法：zsh scripts/aiedu05-formal-experiment.command 冻结目录 授权JSON 新结果目录 [--resume]'
  exit 2
fi
frozen="${1:A}"
approval="${2:A}"
results="${3:A}"
resume=()
if (( $# == 4 )); then
  [[ "$4" == '--resume' ]] || exit 2
  resume=(--resume)
fi
cd "${0:A:h}/.."
python="${AIEDU05_STUDY_PYTHON:-/private/tmp/aiedu05-stage07-venv311/bin/python}"
engine="${AIEDU05_ENGINE_ENV:-/private/tmp/aiedu05-stage08-engine/sandbox.env}"
if [[ ! -r "$frozen/freeze.json" || ! -r "$approval" ]]; then
  print -u2 '请先准备正式冻结清单以及绑定该摘要的外发与预算授权。'
  exit 2
fi

"$python" - "$frozen" "$approval" <<'PY'
import json
from pathlib import Path
import sys
from experiments.ai_edu05.stage10.evaluate import _frozen_inputs
from experiments.ai_edu05.stage10.corpus import sha_bytes
from experiments.ai_edu05.stage10.review import require_attestation
from experiments.ai_edu05.stage11.budget import VERSION
frozen, approval = map(Path, sys.argv[1:])
inputs, _, scenarios, _ = _frozen_inputs(frozen)
gate = json.loads(approval.read_text())
require_attestation(gate, "user_authorized_paid_execution")
expected = sha_bytes((frozen/"freeze.json").read_bytes())
if (len(inputs),len(scenarios)) != (200,100) or gate.get("user_authorized_paid_execution") is not True \
        or gate.get("data_egress_authorized") is not True \
        or gate.get("frozen_sha256") != expected or gate.get("model_snapshot") != VERSION:
    raise SystemExit("请核对正式清单、样本数量、模型版本和数据外发授权")
print(f"已核对授权绑定的冻结 SHA-256  {expected}")
PY

source "$engine"
export AIEDU05_BASE_URL=https://api.deepseek.com AIEDU05_MODEL=deepseek-flash
export AIEDU05_MODEL_VERSION=DeepSeek-V4.1-Flash-1214 AIEDU05_CURRENCY=CNY
export AIEDU05_INPUT_PRICE_PER_M=2 AIEDU05_OUTPUT_PRICE_PER_M=8
if [[ -z ${AIEDU05_API_KEY:-} ]]; then
  read -rs 'AIEDU05_API_KEY?请在此终端输入 DeepSeek API Key（隐藏输入，回车确认）: '
  print
fi
[[ -n $AIEDU05_API_KEY ]] || exit 2
export AIEDU05_API_KEY
"$python" -m experiments.ai_edu05.stage10.evaluate run --mode real --full "$frozen" \
  --approval "$approval" --out "$results" --repeats 2 --batch 20 --continuous "${resume[@]}"
unset AIEDU05_API_KEY DEEPSEEK_API_KEY
if [[ -f "$results/result.json" ]]; then
  "$python" -m experiments.ai_edu05.stage10.paper_report --run-dir "$results" \
    --frozen "$frozen" --out "$results/论文统计_待盲评"
fi
