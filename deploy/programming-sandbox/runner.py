"""仅在独立容器中运行。宿主通过标准输入传送一份提交。"""

import io
import json
import sys


def main():
    # 单行帧避免依赖 Docker 附着连接是否转发 EOF。
    payload = json.loads(sys.stdin.buffer.readline(262_144))
    sys.stdin = io.TextIOWrapper(io.BytesIO(payload["stdin"].encode("utf-8")), encoding="utf-8")
    sys.argv = ["submission.py"]
    program = compile(payload["source"], "submission.py", "exec")
    exec(program, {"__name__": "__main__", "__file__": "submission.py"})


if __name__ == "__main__":
    main()
