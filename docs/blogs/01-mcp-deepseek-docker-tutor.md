# 基于 MCP、DeepSeek 与 Docker 的编程学习辅导 Agent 设计与实现

![封面。MCP、DeepSeek 与 Docker 编程辅导系统](./assets/engineering-cover.png)

**摘要**　让模型看一段 Python 代码并给出解释很容易。难的是让学生知道，系统的判断来自哪一行、哪个用例，以及为什么值得相信。AI_EDU05 把模型的候选诊断、隔离测试和教学提示拆成可追溯的步骤。本文用公开演示里的循环边界错例，走一遍从学生提交到教师回放的流程。

**关键词**　MCP、DeepSeek、Docker、Python AST、确定性编排、教学护栏

## 从一句解释到一条证据链

演示题要求从 1 累加到 n，学生提交的循环使用了 `range(1, n)`。对 n = 1，循环体执行零次，结果为 0。一个有用的提示是让学生先手算 n = 1 时应该累加哪些整数，再对照程序实际进入循环的次数。直接把修复后的循环贴到对话框里，学生就失去了这一步练习。

这个例子也说明了验证的必要性。模型可能把注意力放在初始化语句上，因为输出恰好等于初始值。系统可以用失败用例说明程序确实漏算，再验证候选修改是否修复了对应失败、是否让本来通过的用例回退。学生得到可行动的提示，教师则能追溯这个提示来自哪一组证据。

项目从上游 AI_EDU 复用学生状态、知识图谱、事件流、统一模型网关及已有的 AST 错误模式。毕业设计增加了面向编程辅导的六类 MCP 工具、Docker 执行与验证、两种 Agent、分级提示与发布护栏，以及 FastAPI 工作台和对照评测。公开版保留了上游署名。 [上游项目](https://github.com/codesoldier99/AI_EDU) · [署名与许可说明](../../NOTICE.md)

## 架构与六类 MCP 工具

![系统架构图。FastAPI 接收提交，Agent 通过 MCP 调用 Docker，经验证及护栏后发布提示并记录轨迹](./assets/architecture.png)

学生工作台通过 FastAPI 接收代码和追问，程序负责安排分析、证据收集、候选验证和提示发布。MCP 客户端用 stdio 启动工具服务子进程，工具参数和结果走同一套结构化契约。这样，网页链路和评测脚本可以调用同一套工具。课程和作业数据替换后，编排逻辑仍可按原有契约工作。 [FastAPI 路由](../../apps/api/fast_programming.py) · [MCP 客户端](../../apps/api/programming_mcp.py) · [MCP 服务](../../apps/mcp/server.py)

| MCP 工具 | 返回给调用方的内容 |
| --- | --- |
| `analyze_python_code` | AST 规则发现和语法错误位置，供后续核对 |
| `run_python_sandbox` | 隔离执行状态及受限输出 |
| `run_assignment_tests` | 作业用例的判定和通过数 |
| `query_student_state` | 权限范围内的学生状态 |
| `query_error_patterns` | 既有错误模式及其规则信息 |
| `search_course_materials` | 匹配的课程笔记及出处 |

静态分析先处理无需执行即可判断的情况。Python AST 可以识别可变默认参数这类具有明确结构的模式，也能通过解析异常报告语法位置。循环少一项、比较条件写错等问题通常还要看题意和具体输入。工具结果保留状态、位置和证据，编排层据此决定下一步。学生状态走只读查询，候选诊断没有修改掌握度或写入计分的权限。

## DeepSeek 给出假设，Docker 复测副本

DeepSeek 接入统一模型网关。请求要求结构化 JSON 响应，服务端用 JSON Schema 校验字段，并限制请求和重试次数。固定工程版网页的真实模型路径只为预置的虚构错误提交启用，并依赖模型配置与动态执行证据。系统分别记录模型来源和执行状态，比如离线模型配合真实 Docker，或 Docker 缺席后的静态降级。解读演示和实验时，需要分别核对这两个状态。 [模型网关](../../packages/llm/programming_structured.py) · [Web 辅导流程](../../packages/programming/workbench.py)

模型产出的候选位置和变换建议需要经过受控验证。执行器使用专用 Docker 镜像，禁网、只读根文件系统、非特权用户，同时限制资源、时间和输出。原始提交用于建立测试基线，局部变换应用到副本。Docker 不可用时沿静态路径降级，宿主机不会接手运行学生代码。模型得到结构化观察，隐藏用例预期和参考实现留在服务端。 [执行器](../../packages/programming/docker_sandbox.py) · [部署说明](../AI_EDU05/DEPLOYMENT.md)

只看通过数量容易漏掉回退。比如一个改动修好了 n = 1，却破坏了另一个原来正确的输入，单看总数可能还和原来一样。R02 验证层按用例 ID 配对比较。节选中的 `VALID` 是可比较的测试状态集合。 [验证器源码](../../packages/programming/verification.py)

```python
def compare(before,after,distinct_inputs):
    if not before or not after or before.keys()!=after.keys() or not set(after.values())<=VALID or not set(before.values())<=VALID:
        return "uncertain","incomplete_retest",[],[]
    fixed=sorted(k for k in before if before[k]!="passed" and after[k]=="passed")
    lost=sorted(k for k in before if before[k]=="passed" and after[k]!="passed")
    if lost:
        return "refuted","regression",fixed,lost
    if not fixed:
        return "uncertain","no_observed_repair",[],[]
    if not all(s=="passed" for s in after.values()):
        return "uncertain","partial_repair",fixed,[]
    if distinct_inputs<2:
        return "uncertain","weak_suite",fixed,[]
    return "supported","all_observed_failures_repaired",fixed,[]
```

`supported` 表示现有用例支持这次候选验证。用例覆盖越窄，结论能支持的范围也越窄。异常触发在一处、缺陷来自上游赋值时，仅凭栈顶行容易猜错位置。反过来，模型给出的行号也可能正确，但现有变换无法表达该行的缺陷。把这些状态分别写进工具结果，是为了让后续反馈说明到底缺哪一步证据。

## 学生看到什么，教师看到什么

三级提示从观察问题、聚焦相关位置或概念，到给类比或更具体的验证方向。工作台根据验证状态和交互情况选择级别。学生直接索要整份答案时，程序改用保守的观察式提示。发布前护栏还会检查当前草稿及近期已发布反馈，出现风险或无法确认时使用受控话术。评估护栏时，还需要从整个会话判断是否跨轮拼出了答案。 [提示发布逻辑](../../packages/programming/guardrail_v6.py)

![实际学生工作台。预置错误循环代码与多轮分级提示并排显示](./assets/student-workbench.png)

教师回放按角色和班级范围检查权限。获权教师可看提交和阶段证据，包括 MCP 连接、工具结果、状态转移和发布反馈。回放从记录提取允许展示给该角色的字段，便于看出失败发生在工具连接、验证还是提示生成。两个截图均来自公开工程的浏览器验收，使用虚构演示题、离线辅导和真实 Docker。 [回放源码](../../packages/programming/trace_replay.py)

![实际教师回放。显示虚构演示的多轮切换、学生代码、MCP 连接和状态转移](./assets/teacher-replay.png)

## 运行工程和理解现有边界

在仓库根目录用 Python 3.13 安装 `requirements-test.txt`，运行 `python scripts/programming_workbench.py`，打开 `http://127.0.0.1:18749/`。学生和教师使用终端分别生成的临时演示令牌。动态验证依赖专用 Docker。获准外发的虚构演示可按部署说明配置 DeepSeek，并隐藏输入密钥。工程还提供两种现场扩展示例，新增 MCP 工具后可以由客户端重新发现，注册 P901 规则后可以通过原有静态分析入口检测。 [启动与扩展](../../README.md) · [部署指南](../AI_EDU05/DEPLOYMENT.md)

### 从真工具调用开始排查

本地排查时，我先确认 MCP 能发现工具，再提交预置的边界错例。若工具发现正常却没有用例结果，优先核对工作台回放里有没有 Docker 执行记录。若 Docker 执行正常而结论仍不确定，再看原始测试与候选验证覆盖了哪些输入，是否出现回退。这样能区分服务启动、动态执行和证据不足三个故障点。公开测试夹具适合重复这个过程，也能演示可变默认参数等内置规则。正式数据受控保管，演示复现的范围是工具调用契约与程序行为。

这里也有一个工程取舍。MCP 服务要知道执行镜像和专用 Docker 的连接配置，模型密钥却只由外层网关使用。工作台启动工具服务时只传递所需配置，浏览器只拿学生结果或授权回放。把工具适配器和模型请求放在不同边界里，比在页面代码中把三套权限拼在一起更容易测试。 [MCP 客户端配置](../../apps/api/programming_mcp.py)

R02 共记录 1,600 次诊断和 400 个完整诱导会话。四条件的端到端验证后定位准确率为 44.50% 至 54.50%，低于 70% 的目标。诊断 P95 为 4.146 至 4.604 秒，真实流程复现率为 88.50% 至 94.50%，低于 100% 的目标。响应快、验证后结论可信、足够多的学生提交能被验证，需要分别验收。有关正确位置为何仍未获验证，下一篇给出四条件数据和失败归因。 [R02 对照与分析](./02-deterministic-agent-vs-react.md)

**版本**　本文对应研究基线 `c945ce0`。公开交付标签为 `ai-edu05-final-c945ce0`，可在公开仓库复算 147 个核心运行文件的公开侧哈希。 [GitHub 仓库](https://github.com/linx38818-spec/AI_EDU05) · [最终交付标签](https://github.com/linx38818-spec/AI_EDU05/tree/ai-edu05-final-c945ce0) · [哈希核验方法](../AI_EDU05/core-integrity/README.md)
