# 第五阶段自动评测框架报告

入口为 [evaluate.py](../../experiments/ai_edu05/evaluate.py)。LangGraph `StateGraph` 执行 ReAct 的决策和动作回路。两组使用同一只读虚构学生、同一 MCP stdio 会话和六工具、同一公开输入、探针、模型设置、预算和发布规则。派生“验证候选”动作复用作业单测，按已有工具预算计量。每个样本的两轮次反转分组执行顺序。学生掌握度依据数据库计数检查。

```sh
python -m experiments.ai_edu05.evaluate --group paired --mode mock --repeats 2 --output /absolute/new-mock
python -m experiments.ai_edu05.evaluate --group deterministic --mode mock --pilot --output /absolute/new-deterministic
python -m experiments.ai_edu05.evaluate --group react --mode mock --pilot --output /absolute/new-react
python -m experiments.ai_edu05.evaluate --group paired --mode replay --pilot --repeats 2 \
  --replay /absolute/new-mock/result.json --output /absolute/new-replay
```

启动前启用本地 Docker 并安装 [实验依赖](../../experiments/ai_edu05/requirements.txt)。输出目录需尚不存在。输出 `result.json` 保存配置、实际运行、汇总、失败、模型用量和工具轨迹，`runs.csv` 提供逐运行表格。可用 `--request-ids` 将同一诱导场景发给两组，且保留各自案例号。两组在本地消耗同一虚构题数据库，回放逐条核对提示哈希并保留实时工具执行。真实模式只有五道允许的虚构题，相关配置见 [模型接入报告](AI_EDU05_LLM_INTEGRATION_REPORT.md)。

定位指标分开输出行号准确率与类别＋行号严格准确率。经验证一致率、验证覆盖率和未确定比例各有分母。流程复现用每个样本的工具序列和提示等级核对，少于两次时该值为空。费用仅从有用量的记录计算，缺失不填零。人工复核须对照输出记录中的 `run_id`，填写 `reviewer_ref`、`full_answer_leak`，以及对已验证诊断的 `diagnosis_agrees`。使用 `--score-result /path/result.json --review /path/review.json` 汇总。当相应分母未全面复核，正式人工指标为空。

本地学生演示沿用第三阶段审阅配方和固定客户端，通过原生 HTTP 和浏览器页面运行，支持选择并提交三个固定虚构样例、查看工具相关结果和后续辅导反馈。正式环境所需 FastAPI、真实认证、任意作业提交和学生长期会话仍待接入。教师回放保持既有班级限制，新增实验记录只含虚构快照。

[JSON/CSV 配对结果与原始测试](evidence/stage05/README.md) · [正式实验口径](AI_EDU05_FORMAL_EXPERIMENT_PROTOCOL.md)

## 最终开发复跑

同一批 **20 道题**，每组 **40 次运行**。参考标签仍为工程草案。

| 指标 | 确定性 | LangGraph ReAct |
| --- | ---: | ---: |
| 严格诊断匹配 | 24/40 | 24/40 |
| 已验证覆盖与未确定 | 60%／40% | 60%／40% |
| 已验证结论与草案一致 | 24/24 | 24/24 |
| 平均 MCP 调用 | 3.55 次 | 5.00 次 |
| 平均时延／P95 | 805.83／1,295.69 ms | 834.91／1,300.06 ms |
| 估计输入／输出词元 | 47,712／1,604 | 173,020／3,012 |
| 同题重复工具序列及提示等级一致 | 20/20 | 20/20 |
| 外部调用／实际费用 | 0／0 | 0／0 |

每组 16 次没有候选，涵盖 8 道独立题。人工验证一致率和发布后的正式完整泄露率为空。本轮 mock 模型、候选机制与第四阶段均有差异，分数变化只反映这套开发联调。[最终逐次日志](evidence/stage05/paired-mock/result.json)
