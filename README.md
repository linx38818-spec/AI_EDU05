# AI_EDU05 编程学习辅导 Agent

简体中文 · [English](README.en.md)

本科毕业设计《教学智能体编程学习辅导 Agent 的设计与实现》基于 [AI_EDU](https://github.com/codesoldier99/AI_EDU) 探索如何用可验证的错误诊断支持 Python 编程辅导。系统比较确定性编排与 ReAct 在相同工具和评测条件下的定位、反馈及运行开销。

## 系统能力

- 学生可在本地工作台提交 Python 代码并多轮追问。教师按角色权限查看辅导轨迹。
- MCP 服务提供静态分析、隔离执行、作业测试、学生状态查询、错误模式查询和课程检索六类工具。
- 确定性 Agent 根据结构化证据验证错误假设，并生成分级提示。ReAct 在同一评测入口中作为比较基线。
- 答案泄露护栏检查已生成的提示。动态验证通过受控 Docker，工作台可离线演示。

| 范围 | 上游 AI_EDU | 本课题 |
| --- | --- | --- |
| 基础架构 | 学生状态、知识图谱、事件流、统一模型网关、权限框架 | 复用基础接口，增加独立的编程辅导链路 |
| 辅导 | 基础追问及 AST 错误模式 | 六个 MCP 工具、Docker、确定性编排、ReAct、分级提示与护栏 |
| 应用与研究 | 教学应用、原有测试 | FastAPI 编程工作台与教师回放、配对评测、盲评导出、预算与续跑 |

答辩工作台使用 Python 3.13、FastAPI、MCP Python SDK、Docker、Python AST、SQLite、LangGraph 和 pytest。隔离镜像使用 Python 3.11。DeepSeek 通过统一模型网关接入，工作台默认离线。完整数据流见[系统架构图](docs/AI_EDU05/SYSTEM_ARCHITECTURE.md)。

## 启动与验证

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python scripts/programming_workbench.py
```

打开 [本地工作台](http://127.0.0.1:18749/)，使用终端生成的学生演示令牌，选择「从 1 累加到 n」并提交页面预置的错误代码。教师使用单独令牌访问回放。服务绑定本机地址，默认使用临时数据库。按 Ctrl+C 退出。启用 Docker 后，回放可以显示实际的动态测试和隔离副本验证。

## 自动化验收

在仓库根目录运行以下命令。安装依赖后，测试默认使用虚构输入，无需 DeepSeek 密钥。

```sh
python -m unittest discover -s tests -t tests -v
python -m pytest -ra
python -m pytest -q tests/test_programming_execution.py tests/test_programming_r02_docker.py tests/test_programming_stage07.py
```

| 公开交付条件 | 收集 | 通过 | 跳过 |
| --- | ---: | ---: | ---: |
| 默认 unittest | 464 | 451 | 13 |
| 启用专用 Docker 和可选本机回环的 unittest | 464 | 464 | 0 |
| 默认 pytest | 488 | 475 | 13 |
| 启用专用 Docker 和可选本机回环的 pytest | 488 | 488 | 0 |

按相同 Python 和依赖运行，默认配置的跳过包括 12 项专用 Docker 测试和 1 项可选本机回环测试。四种配置均无失败、无错误。Node.js 和本机回环要求见下文。

研究基线另一套 unittest 记录为 483 项，479 项通过、4 项因缺少外部 DAC-3D 仓库而跳过。公开版省去了上游知识点匹配测试模块的 19 项，另将 3 项真实试卷测试换用相同规格及断言的公开合成试卷。两套测试结果分别报告。[详细验证](docs/AI_EDU05/GITHUB_ENGINEERING_VERIFICATION.md)

`unittest` 收集 `TestCase` 测试。`pytest` 还会收集使用 pytest fixture 的函数测试。全量运行时，启用真实 Docker 测试需按[部署说明](docs/AI_EDU05/DEPLOYMENT.md)设置专用引擎、镜像和 `AIEDU05_RUN_DOCKER_TESTS=1`。可选的本机 HTTP 结构化传输测试使用 `AIEDU05_RUN_LOOPBACK=1`。前端逻辑用例需要 Node.js。测试中的其他回环服务需能绑定本机端口。[具体跳过原因与实测结果](docs/AI_EDU05/GITHUB_ENGINEERING_VERIFICATION.md)

## MCP 工具与答辩扩展

标准 MCP stdio 客户端可通过 `python -m apps.mcp.server` 启动服务。

| 工具 | 作用 |
| --- | --- |
| `analyze_python_code` | 用 AST 分析 Python 源码 |
| `run_python_sandbox` | 在受限 Docker 中执行 |
| `run_assignment_tests` | 执行作业用例并返回判定 |
| `query_student_state` | 按权限读取学生状态 |
| `query_error_patterns` | 查询 AST 规则和已复核的错误模式 |
| `search_course_materials` | 检索已选课程笔记并返回出处 |

```sh
python -m experiments.ai_edu05.stage11.defense_tool
python -m pytest -q tests/test_programming_data_and_rules.py -k old_client
```

第一条命令验证工具从 6 个变为 7 个并调用新工具。第二条验证 P901 错误模式可由原有客户端发现。[安装、Docker 与 DeepSeek 配置](docs/AI_EDU05/DEPLOYMENT.md)

## 交付版本与测试数据

- 最终研究基线为 `c945ce0`（完整提交 `c945ce098d58f080cc18674a1c0f62a78996f7d4`），用于答辩及 R02 正式实验。
- 公开工程内容提交为 `c76b7f5e06ab7db4ab93be3683ca590b5cabe917`。封版提交补齐了发布文档，公开交付的确切提交由 [`ai-edu05-final-c945ce0` 标签](https://github.com/linx38818-spec/AI_EDU05/tree/ai-edu05-final-c945ce0) 指定。在本机可执行 `git rev-parse 'ai-edu05-final-c945ce0^{commit}'` 读取完整 SHA。最终交付标签仍指向 `40d2e3e4e76fa42e51b1225a38734da85e98b3ce`。后续文档、博客及数据核验资料更新仅保留在 `main`。
- 公开课程、试卷、20 道编程题和护栏样例用于功能验证。考试题面、测试数据和标签属于公开合成夹具。R02 原始数据、隐藏用例、评审记录和模型原始请求由研究工作区受控保管。

查看[逐项版本说明](RELEASE_STATUS.md)、[上游与第三方署名](NOTICE.md)和[正式实验协议](docs/AI_EDU05/AI_EDU05_FORMAL_EXPERIMENT_PROTOCOL.md)。

[147 个核心运行文件的 SHA-256 证据与公开核验方法](docs/AI_EDU05/core-integrity/README.md)。

## 技术博客

- [基于 MCP、DeepSeek 与 Docker 的编程学习辅导 Agent 设计与实现](docs/blogs/01-mcp-deepseek-docker-tutor.md)
- [确定性 Agent 与 ReAct 实战对比：从 2000 次实验看验证准确性与覆盖率的权衡](docs/blogs/02-deterministic-agent-vs-react.md)

[博客导航、图表与公开汇总数据](docs/blogs/README.md)

[R02 正式数据与论文 v1.3.0 一致性核查](docs/blogs/r02-data-consistency-audit.md)。
