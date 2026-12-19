"""只开放虚构题的学生演示。首次接入真实代码须使用独立的授权配置。"""

from os import getenv

from packages.agents.programming_tutor import ProgrammingTutor, TutorTrace
from packages.llm.programming_demo import ProgrammingDemoClient
from packages.programming.docker_sandbox import DockerSandbox, SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank

from ..microapi import HTTPError


DEMO_IDS = ("sum-inclusive", "independent-batches", "rectangle-area")


def _demo(req):
    if getenv("AIEDU05_STUDENT_TUTOR") != "1":
        raise HTTPError(404, "学生演示当前未启用")
    if not req.headers.get("x-auth-token") or req.principal.get("sid") != "AIEDU05-DEMO-STUDENT":
        raise HTTPError(403, "请使用获准的虚构学生")
    if req.principal["klass"] != "AIEDU05-DEMO":
        raise HTTPError(403, "请使用获准的虚构班级")


def register(app):
    @app.get("/api/programming-student", role="student")
    def questions(req):
        _demo(req)
        bank = JsonQuestionBank()
        return {"items": [{"id": ident, "title": question.title, "statement": question.statement,
                          "source": question.incorrect}
                         for ident in DEMO_IDS if (question := bank.get(ident)) is not None]}

    @app.post("/api/programming-student", role="student")
    def submit(req):
        _demo(req)
        if len(req.body) > 20_000:
            raise HTTPError(400, "请求过长")
        body = req.json
        if not isinstance(body, dict) or set(body) != {"assignment_id", "source"}:
            raise HTTPError(400, "需要题号与源码")
        ident = body["assignment_id"]
        bank = JsonQuestionBank()
        question = bank.get(ident) if ident in DEMO_IDS else None
        if question is None or body["source"] != question.incorrect:
            raise HTTPError(400, "本页只接受仓库的固定虚构提交")
        try:
            tool = DockerSandbox.from_environment()
        except SandboxUnavailable:
            raise HTTPError(503, "本地 Docker 演示不可用") from None
        agent = ProgrammingTutor(bank, tool, hypothesis_client=ProgrammingDemoClient())
        trace = TutorTrace()
        feedback, result = agent.run(ident, body["source"], trace)
        return {"id": ident, "hint": feedback.message, "hint_level": feedback.hint_level,
                "status": feedback.status, "baseline_count": result.baseline.passed if result.baseline else None,
                "case_count": result.baseline.total if result.baseline else None,
                "interaction_id": trace.run_id, "mode": "synthetic_mock"}
