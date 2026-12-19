#!/bin/zsh
set -euo pipefail
unsetopt XTRACE
umask 077
cd "${0:A:h}/.."
pair_output="$PWD/../../05_实验与评测/第十一阶段_研究验收/本地受控/真模型冒烟-$(date +%Y%m%d-%H%M%S)"
engine_env="${AIEDU05_ENGINE_ENV:-/private/tmp/aiedu05-stage08-engine/sandbox.env}"
source "$engine_env"
export AIEDU05_BASE_URL=https://api.deepseek.com
export AIEDU05_MODEL=deepseek-flash
export AIEDU05_MODEL_VERSION=DeepSeek-V4.1-Flash-1214
export AIEDU05_CURRENCY=CNY
export AIEDU05_INPUT_PRICE_PER_M=2 AIEDU05_OUTPUT_PRICE_PER_M=8
if [[ -z ${AIEDU05_API_KEY:-} ]]; then
  read -rs 'AIEDU05_API_KEY?请输入新 DeepSeek Key（隐藏输入，回车确认）: '
  printf '\n'
fi
[[ -n $AIEDU05_API_KEY ]]
export AIEDU05_API_KEY
study_python="${AIEDU05_STUDY_PYTHON:-/private/tmp/aiedu05-stage07-venv311/bin/python}"
exec "$study_python" -m experiments.ai_edu05.stage10.evaluate run --mode smoke-real --out "$pair_output"
