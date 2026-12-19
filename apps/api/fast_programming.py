"""独立 FastAPI 编程演示，复用上游身份映射和班级权限。"""

import hmac
import json
from os import getenv
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from apps.api import auth
from apps.api.microapi import HTTPError
from apps.api.programming_evidence import evidence_board
from apps.api.programming_mcp import open_mcp
from packages.programming.workbench import DialogueLimit, submit_turn, workbench_items
from packages.core.config import ROOT
from packages.llm.programming_web import configured_web_model
from packages.programming.course_workflow import COURSE_CODE, DEMO_CLASS, CourseAccessError, assignments, submit
from packages.programming.trace_replay import teacher_detail, teacher_list


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    assignment_id: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")
    source: str = Field(min_length=1, max_length=16_384)
    course: str = Field(default=COURSE_CODE, min_length=1, max_length=20)


class WorkbenchSubmission(Submission):
    session_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    message: str = Field(default="", max_length=600)


def _demo_resolver(token: str) -> dict:
    if getenv("AIEDU05_FASTAPI_DEMO") != "1":
        raise ValueError
    mapping = json.loads(getenv("AIEDU05_FASTAPI_DEMO_TOKENS", "{}"))
    if not isinstance(mapping, dict):
        raise ValueError
    for secret, upstream in mapping.items():
        if (len(secret) >= 24 and isinstance(upstream, str)
                and upstream.startswith(("student:", "teacher:"))
                and hmac.compare_digest(secret.encode(), token.encode())):
            return auth.resolve(upstream)
    raise ValueError


def create_app(resolver=None, *, mcp_factory=open_mcp, model_factory=configured_web_model):
    auth_resolve = resolver if resolver is not None else _demo_resolver
    app = FastAPI(title="AI_EDU05 编程辅导", docs_url=None, redoc_url=None, openapi_url=None)
    turns = BoundedSemaphore(1)
    try:
        model = model_factory()
        model_mode = "deepseek" if model is not None else "offline"
    except (ValueError, OSError):
        model, model_mode = None, "config_unavailable"

    @app.middleware("http")
    async def confidential_response(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Vary"] = "X-Auth-Token"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "输入无效"}, status_code=422)

    def principal(token, role):
        try:
            if not token:
                raise ValueError
            record = auth_resolve(token)
        except (HTTPError, ValueError, TypeError):
            raise HTTPException(401, "无效身份") from None
        if record.get("role") != role:
            raise HTTPException(403, "当前角色无权访问")
        if role == "student" and record.get("klass") != DEMO_CLASS:
            raise HTTPException(403, "只能访问获准的虚构班级")
        return record

    Identity = Annotated[str | None, Header(max_length=512)]

    @app.get("/api/programming-student")
    @app.get("/api/programming-courses/{course}/assignments")
    def student_assignments(x_auth_token: Identity = None, course: str = COURSE_CODE):
        student = principal(x_auth_token, "student")
        try:
            return {"items": assignments(student["klass"], course)}
        except CourseAccessError:
            raise HTTPException(404, "课程不存在或未授权") from None

    @app.post("/api/programming-student")
    def submit_assignment(body: Submission, x_auth_token: Identity = None):
        student = principal(x_auth_token, "student")
        try:
            return submit(student, body.course, body.assignment_id, body.source)
        except CourseAccessError:
            raise HTTPException(404, "作业不存在或未授权") from None
        except ValueError:
            raise HTTPException(400, "本地演示仅接受固定虚构提交") from None

    @app.get("/api/programming-workbench")
    def workbench(x_auth_token: Identity = None):
        student = principal(x_auth_token, "student")
        return {"items": workbench_items(student), "model_mode": model_mode}

    @app.post("/api/programming-workbench")
    def run_workbench(body: WorkbenchSubmission, x_auth_token: Identity = None):
        student = principal(x_auth_token, "student")
        if not turns.acquire(blocking=False):
            raise HTTPException(429, "工作台正在处理另一次提交，请稍后再试")
        try:
            return submit_turn(student, body.course, body.assignment_id, body.source, body.message,
                               body.session_id, model=model, mcp_factory=mcp_factory)
        except CourseAccessError:
            raise HTTPException(404, "作业或会话不存在或未授权") from None
        except DialogueLimit as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(400, "源码为空或超出工作台限制") from None
        finally:
            turns.release()

    @app.get("/api/programming-evidence")
    def read_evidence():
        return evidence_board()

    def teacher_classes(token):
        principal_record = principal(token, "teacher")
        return [klass for klass in principal_record["klasses"] if klass == DEMO_CLASS]

    @app.get("/api/programming-replay")
    def replay_list(x_auth_token: Identity = None):
        return {"items": teacher_list(teacher_classes(x_auth_token))}

    @app.get("/api/programming-replay/{run_id}")
    def replay_detail(run_id: str, x_auth_token: Identity = None):
        result = teacher_detail(run_id, teacher_classes(x_auth_token))
        if result is None:
            raise HTTPException(404, "找不到可查看的会话")
        return result

    @app.get("/", response_class=HTMLResponse)
    @app.get("/teacher/", response_class=HTMLResponse)
    def home():
        return (ROOT / "apps/web/programming-home.html").read_text(encoding="utf-8")

    app.mount("/", StaticFiles(directory=ROOT / "apps/web"), name="web")
    return app
