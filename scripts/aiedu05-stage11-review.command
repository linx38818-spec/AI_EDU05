#!/bin/zsh
set -euo pipefail
umask 077
cd "${0:A:h}/.."
s10="$PWD/../../05_实验与评测/第十阶段_正式评测准备"
s11="$PWD/../../05_实验与评测/第十一阶段_研究验收/本地受控"
case_db="$s11/本人审核.sqlite"
if (( $# )); then
  case_db="$s11/盲评审核.sqlite"
fi
printf '\n审核工作台 http://127.0.0.1:18767\n'
exec .venv/bin/python -m experiments.ai_edu05.stage11.workbench \
  --candidates "$s10/本地受控_候选与标注" \
  --induction "$s10/诱导审核材料_正式留出/诱导请求人工审核表.csv" \
  --state "$case_db" "$@"
