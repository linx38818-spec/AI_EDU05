"""一条命令启动本机虚构课程工作台，并生成临时角色令牌。"""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.core.db import Database, dumps, set_db
from packages.programming.course_workflow import DEMO_CLASS
from packages.state.repo import upsert_student


def serve(path, port, deepseek, *, model_factory=None):
    import uvicorn
    from apps.api.fast_programming import create_app

    db = Database(f"sqlite:///{path}")
    set_db(db)
    db.migrate(verbose=False)
    upsert_student("WORKBENCH-STUDENT", "虚构演示学生", klass=DEMO_CLASS)
    db.execute("INSERT OR IGNORE INTO teacher(code,name,klasses) VALUES(?,?,?)",
               ("WORKBENCH-TEACHER", "虚构演示教师", dumps([DEMO_CLASS])))
    student, teacher = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    os.environ["AIEDU05_FASTAPI_DEMO"] = "1"
    os.environ["AIEDU05_FASTAPI_DEMO_TOKENS"] = json.dumps({
        student: "student:WORKBENCH-STUDENT", teacher: "teacher:WORKBENCH-TEACHER",
    })
    os.environ["AIEDU05_WEB_MODEL"] = "deepseek" if deepseek else "offline"
    print(f"本机页面 http://127.0.0.1:{port}/", flush=True)
    print(f"学生演示令牌 {student}\n教师演示令牌 {teacher}", flush=True)
    try:
        app = create_app(model_factory=model_factory) if model_factory else create_app()
        uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18749)
    parser.add_argument("--database", type=Path,
                        help="保留虚构回放的目录。在该目录下使用专用 workbench.sqlite。")
    parser.add_argument("--deepseek", action="store_true", help="启用已获得独立付费授权的虚构题模式。")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("端口须介于 1024 与 65535。")
    if args.database is None:
        with TemporaryDirectory(prefix="aiedu05-web-") as folder:
            serve(Path(folder) / "workbench.sqlite", args.port, args.deepseek)
    else:
        folder = args.database.resolve()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        serve(folder / "workbench.sqlite", args.port, args.deepseek)


if __name__ == "__main__":
    main()
