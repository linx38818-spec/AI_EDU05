"""本地虚构班级的课程作业、辅导与轨迹。"""


from packages.agents.programming_tutor import ProgrammingTutor, TutorTrace
from packages.llm.programming_demo import ProgrammingDemoClient
from packages.programming.docker_sandbox import DockerSandbox, SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.static_analysis import analyze_source
from packages.programming.trace_replay import save_demo_run
from packages.programming.answer_leakage import FALLBACK
from packages.programming.guardrail_v6 import publish_hint


DEMO_CLASS = "AIEDU05-DEMO"
COURSE_CODE = "G18Z21021"
DEMO_IDS = ("sum-inclusive", "independent-batches", "rectangle-area")


class CourseAccessError(ValueError):
    """当前身份未获虚构课程或作业权限。"""


def assignments(klass, course):
    if (klass, course) != (DEMO_CLASS, COURSE_CODE):
        raise CourseAccessError("课程不存在或未授权")
    bank = JsonQuestionBank()
    return [{"id": ident, "title": question.title, "statement": question.statement,
             "source": question.incorrect, "course": course}
            for ident in DEMO_IDS if (question := bank.get(ident)) is not None]


def submit(student, course, assignment_id, source, executor_factory=None):
    if student["klass"] != DEMO_CLASS or course != COURSE_CODE or assignment_id not in DEMO_IDS:
        raise CourseAccessError("作业不存在或未授权")
    bank = JsonQuestionBank()
    question = bank.get(assignment_id)
    if question is None or source != question.incorrect:
        raise ValueError("本地演示仅接受所选作业的固定虚构提交")
    trace = TutorTrace()
    factory = executor_factory if executor_factory is not None else DockerSandbox.from_environment
    try:
        executor = factory()
        agent = ProgrammingTutor(bank, executor, hypothesis_client=ProgrammingDemoClient())
        feedback, result = agent.run(assignment_id, source, trace)
        response = {"hint": feedback.message, "hint_level": feedback.hint_level, "status": feedback.status,
                    "baseline_count": result.baseline.passed if result.baseline else None,
                    "case_count": result.baseline.total if result.baseline else None, "mode": "synthetic_mock"}
        if result.reason == "execution_unavailable":
            response["mode"] = "offline_static"
    except SandboxUnavailable:
        scanned = analyze_source(source)
        trace.record("tool", tool="analyze_python_code", status=scanned.status,
                     findings=[{"code": row.rule, "line": row.line} for row in scanned.diagnostics])
        trace.record("tool_error", tool="run_python_sandbox", reason="execution_unavailable")
        response = {"hint": FALLBACK, "hint_level": 1, "status": "uncertain",
                    "baseline_count": None, "case_count": None, "mode": "offline_static"}
    response["hint"], guard = publish_hint(response["hint"], question)
    trace.record("leakage_check", verdict=guard.status, reason=guard.reason)
    save_demo_run(trace.run_id, student["student_id"], question, "deterministic", trace.entries,
                  response["status"], response["hint"])
    return {**response, "id": assignment_id, "interaction_id": trace.run_id}
