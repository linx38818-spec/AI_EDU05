# 系统架构 / System architecture

```mermaid
flowchart TD
    S["学生工作台 / Learner workbench"] --> F["FastAPI 身份和会话 / Auth and session"]
    F --> A["确定性教学 Agent / Tutor state machine"]
    F --> R["教师回放 / Teacher replay"]
    A --> M["本地 MCP Server / stdio"]
    A --> L["统一模型网关 / Optional DeepSeek"]
    M --> C["AST、错误模式、课程、学生状态"]
    M --> D["Docker 沙箱与作业测试"]
    C --> A
    D --> A
    L --> A
    A --> H["三级提示与答案泄露护栏"]
    H --> S
    H --> E["SQLite 事件和回放记录"]
    E --> R
    P["配对评测 / Paired evaluation"] --> A
    P --> B["ReAct 基线 / LangGraph"]
    B --> M
    B --> L
```

| 路径 | 关键边界 |
| --- | --- |
| `apps/api/fast_programming.py` | 分开解析学生与教师角色，教师回放按班级范围读取 |
| `packages/agents/programming_tutor.py` | 按结构化证据推进辅导，无法证实的假设保留不确定 |
| `apps/mcp/server.py`、`packages/programming/` | 通过 stdio 注册工具，学生代码仅在隔离容器中动态验证 |
| `packages/llm/programming_structured.py` | 负责结构化模型交互和用量记录，正式配置受预算约束 |
| `experiments/ai_edu05/stage10/evaluate.py` | 同条件配对运行、记录失败和断点，并导出盲评材料 |

正式评分标签和隐藏用例用于本地评分。外部模型接收经过筛选的题面、代码及结构化观察。
