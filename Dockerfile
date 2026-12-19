# 院长实验班 AI 教学系统 · 容器镜像
#
# 依赖刻意极简：全仓库只有一个第三方包（PyYAML，读 config.yaml）。
# 其余全部标准库，见 CLAUDE.md 第 4 节的选型理由——这条在打镜像时体现为
# "不用装一堆包"，构建快、镜像小、攻击面也小。
#
# 数据库与配置一律不打进镜像：
#   - sqlite 文件通过 AIEDU_DB_URL 指向持久卷（k8s Deployment 里挂 /data）
#   - LLM Key 等敏感项通过环境变量注入（k8s Secret），不写 config.yaml
FROM python:3.12-slim

RUN pip install --no-cache-dir PyYAML==6.0.2

WORKDIR /app
COPY apps ./apps
COPY packages ./packages
COPY migrations ./migrations
COPY scripts ./scripts
COPY skills ./skills

# 非 root 运行；/data 是持久卷的挂载点，运行前必须能写
RUN useradd -u 10001 -m aiedu && mkdir -p /data && chown -R aiedu:aiedu /app /data
USER aiedu

ENV AIEDU_HOST=0.0.0.0 \
    AIEDU_PORT=8900 \
    AIEDU_DB_URL=sqlite:////data/aiedu.db \
    PYTHONUNBUFFERED=1

EXPOSE 8900
CMD ["python3", "-m", "apps.api.server"]
