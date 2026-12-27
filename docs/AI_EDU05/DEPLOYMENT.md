# 安装、启动与部署 / Setup and deployment

## 本机离线工作台

在仓库根目录使用 Python 3.13，按 [README](../../README.md) 安装依赖。运行 `python scripts/programming_workbench.py`。服务绑定 127.0.0.1:18749，终端显示两个临时角色令牌。程序退出时会清理默认的临时演示数据库。需要保留虚构回放时，可指定 `--database ./var/local-demo`。

学生选「从 1 累加到 n」，提交预置漏算最后一项的代码。教师用终端生成的另一枚令牌访问「教师回放」。只有启用专用 Docker 后才可执行用户提交代码。遗留上游的 `make setup` 依赖完整教学数据，本公开编程交付使用上述工作台命令初始化。

## 真实 Docker 验证

在独立、允许执行教学测试的 Docker 引擎上构建镜像。本地 Docker 服务仅供宿主程序访问。

```sh
export AIEDU05_DOCKER_SOCKET='/path/to/approved/docker.sock'
docker --host "unix://$AIEDU05_DOCKER_SOCKET" build -t aiedu05-sandbox:local deploy/programming-sandbox
export AIEDU05_DOCKER_IMAGE="$(docker --host "unix://$AIEDU05_DOCKER_SOCKET" image inspect --format '{{.Id}}' aiedu05-sandbox:local)"
export AIEDU05_DOCKER_ENABLED=1
export AIEDU05_RUN_DOCKER_TESTS=1
export AIEDU05_RUN_LOOPBACK=1
python -m pytest -q tests/test_programming_execution.py tests/test_programming_r02_docker.py tests/test_programming_stage07.py
```

## 实时 DeepSeek，适用于获准外发的虚构演示题

先按官方控制台核对模型 ID、版本和账户价格，填入终端环境。下面是 macOS 默认 Zsh 的配置示例，`AIEDU05_MODEL_VERSION` 为本次运行使用的版本标签。预算与单次调用次数仍由程序检查。将示例参数替换成你本人批准的配置后执行。

```zsh
(
  export AIEDU05_BASE_URL='https://api.deepseek.com'
  export AIEDU05_MODEL='deepseek-flash'
  read -r 'AIEDU05_MODEL_VERSION?实际模型版本：'
  read -r 'AIEDU05_INPUT_PRICE_PER_M?每百万输入 Token 价格（人民币）：'
  read -r 'AIEDU05_OUTPUT_PRICE_PER_M?每百万输出 Token 价格（人民币）：'
  read -r 'AIEDU05_WEB_APPROVED_BUDGET?本次批准预算（人民币）：'
  export AIEDU05_MODEL_VERSION AIEDU05_INPUT_PRICE_PER_M AIEDU05_OUTPUT_PRICE_PER_M AIEDU05_WEB_APPROVED_BUDGET
  export AIEDU05_CURRENCY='CNY' AIEDU05_WEB_CALL_LIMIT='12'
  export AIEDU05_WEB_LEDGER="$PWD/var/approved-demo-budget.sqlite"
  export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
  umask 077
  mkdir -p var
  read -rs 'AIEDU05_API_KEY?DeepSeek API Key（隐藏输入）：'
  printf '\n'
  [[ -n "$AIEDU05_API_KEY" ]] || exit 1
  export AIEDU05_API_KEY
  python scripts/programming_workbench.py --deepseek
)
```

外部调用要求可用的 Docker 动态验证证据。若 Docker、模型配置或请求不可用，工作台会标记降级并使用本地辅导链路。演示程序应保持只监听本机，角色令牌属于临时演示凭据。

## 实验记录

`experiments/ai_edu05/stage10/evaluate.py` 为正式评测入口，`scripts/aiedu05-formal-experiment.command` 会检查冻结文件和授权。冻结集、人工标签、私有用例、模型原始请求均由受控研究工作区保存。公开配套数据只支持工程演示与测试。具体内容见[发布映射](../../RELEASE_STATUS.md)。
