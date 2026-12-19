"""教师只读回放接口，沿用现有演示鉴权。"""

from os import getenv

from packages.programming.trace_replay import teacher_detail, teacher_list

from ..microapi import HTTPError


def _classes(request):
    if getenv("AIEDU05_TRACE_REPLAY") != "1":
        raise HTTPError(404, "回放当前未启用")
    if not request.headers.get("x-auth-token"):
        raise HTTPError(401, "请通过请求头提交教师令牌")
    return request.principal.get("klasses", ())


def register(app):
    @app.get("/api/programming-replay", role="teacher")
    def listing(request):
        return {"items": teacher_list(_classes(request))}

    @app.get("/api/programming-replay/{run_id}", role="teacher")
    def detail(request):
        row = teacher_detail(request.path_params["run_id"], _classes(request))
        if row is None:
            raise HTTPError(404, "找不到可查看的会话")
        return row
