# 公开交付版本映射

| 版本 | 用途 |
| --- | --- |
| `c945ce098d58f080cc18674a1c0f62a78996f7d4` | 本机答辩工程和 R02 正式实验基线 |
| `c747dca348f40b246b1ca7e8f9631cf03c98fd8a` | 原公开仓 main |
| `1e5e5a1bd71ea7296e8245c3d4bb299f59c29c7e` | 原脱敏发布候选 |
| `c76b7f5e06ab7db4ab93be3683ca590b5cabe917` | 整改后的公开工程内容提交 |
| [`ai-edu05-final-c945ce0`](https://github.com/linx38818-spec/AI_EDU05/tree/ai-edu05-final-c945ce0) | 公开封版标签。使用 `git rev-parse 'ai-edu05-final-c945ce0^{commit}'` 解析完整 SHA |

## 相对研究基线

- 所有 `apps/api/`、`apps/mcp/`、`packages/`、`migrations/` 和 `deploy/programming-sandbox/` 的基线文件逐字节一致。保留确定性 Agent、ReAct、运行时证据、Docker 约束及评分代码。
- `experiments/ai_edu05/stage10/corpus.py`、`review.py`、`teaching_families.py` 沿用公开版的资料脱敏。正式语料、诱导文本、人工标注及盲评记录留在受控目录。
- `data/seed/course_ml.yaml` 和三份 `data/seed/kb/course_*.md` 用于公开演示。`data/seed/exam_ml_demo.yaml` 为 50 道公开合成题。其规格和判分测试沿用相同断言。
- `data/fixtures/` 和 `skills/` 恢复已核验的开发资源。编程目录中有 20 道编程工作台练习，另有一个供旧作业判分接口使用的虚构用例。阶段四固定响应数据只保留诊断审计用字段。
- `tests/conftest.py` 在测试进程内临时注入合成输入，覆盖数量、来源区分、冻结、拒绝未审核样本和外发白名单。`pytest.ini` 配置上游与编程测试的导入路径。
- 公共发布范围是 AI_EDU05 编程辅导及其测试、评测代码。上游其他教学项目资料、原试卷和答案、受控数据及原始实验记录保留在原研究目录。

交付说明与上游归属见 [README](README.md) 和 [NOTICE](NOTICE.md)。
