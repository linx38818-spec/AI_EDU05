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

技术栈为 Python 3.11、FastAPI、MCP Python SDK、Docker、Python AST、SQLite、LangGraph 和 pytest。DeepSeek 通过统一模型网关按授权接入，默认离线。完整数据流见[系统架构图](docs/AI_EDU05/SYSTEM_ARCHITECTURE.md)。

## 启动与验证

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r apps/api/requirements-programming.txt -r experiments/ai_edu05/requirements.txt pytest
python scripts/programming_workbench.py
```

打开 [本地工作台](http://127.0.0.1:18749/)，使用终端生成的学生演示令牌，选择「演示题：计算整数的两倍」。教师使用单独的令牌访问教师回放。该题及其两个用例随代码公开。配置 Docker 后可运行动态验证。

```sh
python -m pytest -q tests/test_programming_formal_execution.py tests/test_programming_static_analysis.py
python -m apps.mcp.server
```

MCP 的 stdio 服务由客户端启动。详细步骤见[安装、启动与部署](docs/AI_EDU05/DEPLOYMENT.md)、[工程验证报告](docs/AI_EDU05/GITHUB_ENGINEERING_VERIFICATION.md)和[正式实验协议](docs/AI_EDU05/AI_EDU05_FORMAL_EXPERIMENT_PROTOCOL.md)。

交付基线为本机研究提交 `cece392`。正式数据、隐藏测试及其答案、人工标签和原始实验记录由研究工作区受控保管。正式运行需离线核准的数据与独立的外发、预算授权。上游与第三方归属见 [NOTICE](NOTICE.md)。
