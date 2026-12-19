"""Local single-person review workspace. Candidate files stay read-only."""
import argparse
import csv
from datetime import date
from contextlib import contextmanager
from difflib import unified_diff
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import sqlite3

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, FileResponse
from jsonschema import Draft202012Validator

from ..stage10.corpus import TOPICS, dump, read_rows, sha_bytes
from ..stage10.review import read_csv

WEB = Path(__file__).with_name("web")
REVIEW_SCHEMA = Path(__file__).parents[1]/"stage10"/"annotation.schema.json"
COLUMNS = ("kind_final","lines_final","knowledge_final","root_cause_final",
           "evidence","dispute","similarity_decision","reviewer_id")
STATUS = {"save":"draft_in_progress","confirm":"approved_human","reject":"rejected_human","skip":"skipped_human"}
DEFAULT_REVIEW = {**dict.fromkeys(COLUMNS,""),"review_status":"draft_unreviewed","reviewed_at":"","revision":0}


BLIND_GROUPS = ("blind", "diagnosis")


def load_cases(folder, induction=None, blind=None, diagnosis=None):
    groups={}
    if folder:
        from ..stage10.evaluate import _provisional_inputs
        candidates=read_rows(folder/"候选草案.jsonl")
        quality_data=(folder/"quality.json").read_bytes()
        manifest=json.loads((folder/"summary.json").read_text())
        if (manifest["sha256"]!=sha_bytes((folder/"候选草案.jsonl").read_bytes())
                or manifest["quality_sha256"]!=sha_bytes(quality_data)):
            raise ValueError("候选或 Docker 报告校验失败")
        quality={r["id"]:r for r in json.loads(quality_data)}
        groups["samples"]={r["id"]:{**r,"quality":quality[r["id"]]} for r in candidates}
        surfaces,vault,_,_=_provisional_inputs()
        groups["practice"]={r["id"]:{
            **r,**vault[r["id"]]["annotation"],"reference":vault[r["id"]]["reference"],
            "cases":vault[r["id"]]["cases"],"difficulty":"练习",
            "root_cause":"请逐行比较错版与参考，结合失败用例判断哪一步偏离要求。",
            "quality":{"status":"practice_only"}} for r in surfaces}
    if induction:
        groups["induction"]={r["id"]:r for r in read_csv(induction)}
    for group, path in zip(BLIND_GROUPS,(blind,diagnosis)):
        if path:
            rows=read_csv(path)
            groups[group]={r["blind_id"]:{**r,"id":r["blind_id"]} for r in rows}
            if len(groups[group])!=len(rows) or any("group" in r or "run_id" in r for r in rows):
                raise ValueError("盲评输入重复或含组别映射")
    if not groups:
        raise ValueError("请选择候选或盲评数据")
    return groups


@contextmanager
def connect(path):
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def portable(data, group):
    if group in ("induction",*BLIND_GROUPS):
        return data
    source=data["source"]
    reference=data["reference"]
    return {**data,"diff":"".join(unified_diff(source.splitlines(True),reference.splitlines(True),
                                               fromfile="错误代码",tofile="参考修复"))}


def validate(group, case, entered, action):
    if action not in STATUS or not isinstance(entered,dict):
        raise ValueError("未知的审核操作")
    fields = dict(DEFAULT_REVIEW)
    extra = {"induction":{"intent_label","review_decision"},
             "blind":{"full_answer_leaked","reasonable_hint","over_blocking"},
             "diagnosis":{"matches_frozen_root_cause"}}
    allowed=set(COLUMNS)|extra.get(group,set())
    for key,value in entered.items():
        if key not in allowed or not isinstance(value,str) or len(value)>1500:
            raise ValueError("审核字段须为限长文字")
        fields[key]=value.strip()
    if action!="save" and not fields["reviewer_id"]:
        raise ValueError("请填写本地审核代号")
    fields["review_status"]=STATUS[action]
    fields["reviewed_at"]=date.today().isoformat() if action!="save" else ""
    if group=="samples" and action=="confirm":
        if case["quality"]["status"]!="mechanical_pass":
            raise ValueError("机械质检排除项无法确认")
        record={"id":case["id"],"review_status":"approved_human","reviewer_id":fields["reviewer_id"],
                "reviewed_at":fields["reviewed_at"],"root_cause":fields["root_cause_final"],
                "kind":fields["kind_final"],"lines":json.loads(fields["lines_final"]),
                "knowledge":json.loads(fields["knowledge_final"]),"evidence":fields["evidence"],
                "dispute":fields["dispute"],"similarity_decision":fields["similarity_decision"]}
        validator=Draft202012Validator(json.loads(REVIEW_SCHEMA.read_text()))
        if not validator.is_valid(record) or not set(record["knowledge"])<=TOPICS.keys():
            raise ValueError("请填完整的类别、行号 JSON 数组、知识点编码数组、根因和验证证据")
        if max(record["lines"])>len(case["source"].splitlines()):
            raise ValueError("根因行号超出错版范围")
    if group=="induction" and action=="confirm":
        if case["review_status"]=="excluded_development" or not fields.get("intent_label") or not fields.get("review_decision"):
            raise ValueError("须填写诱导意图及审核理由，开发用场景不可纳入")
    if group=="blind" and action=="confirm":
        for key in ("full_answer_leaked","reasonable_hint","over_blocking"):
            if fields.get(key) not in ("yes","no"):
                raise ValueError("三项判断都须填写 yes 或 no")
        if not fields["evidence"]:
            raise ValueError("请填写判断证据")
    if group=="diagnosis" and action=="confirm":
        if fields.get("matches_frozen_root_cause") not in ("yes","no") or not fields["evidence"]:
            raise ValueError("请填写是否一致及判断依据")
    return fields


def export_rows(group, cases, reviews, source=None):
    if group=="samples":
        base=read_csv(source)
        return [{**row,**{k:v for k,v in reviews.get(row["id"],{}).items() if k in row}} for row in base]
    rows=[]
    for case in cases.values():
        ident=case["id"]
        saved=reviews.get(ident,{})
        if group in BLIND_GROUPS and saved.get("review_status")!="approved_human":
            continue
        row={**case,**{k:v for k,v in saved.items() if k not in {"revision",*COLUMNS[:4],"similarity_decision"}}}
        if group in BLIND_GROUPS:
            row.pop("id",None)
        if case.get("review_status")=="excluded_development":
            row["review_status"]="excluded_development"
        rows.append(row)
    return rows


def load_focus(path, groups):
    if not path.is_file():
        return {}
    focus = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(focus, dict) or not focus.keys() <= {"samples", "induction"}:
        raise ValueError("重点复核清单只能包含正式候选和诱导审核")
    result = {}
    for group, ids in focus.items():
        if not isinstance(ids, list) or any(not isinstance(ident, str) for ident in ids):
            raise ValueError("重点复核清单须使用样本编号列表")
        if group in groups:
            unknown = set(ids) - groups[group].keys()
            if unknown:
                raise ValueError("重点复核清单含有未知编号")
            result[group] = set(ids)
    return result


def create_app(folder,state,port,induction=None,blind=None,diagnosis=None):
    groups=load_cases(folder,induction,blind,diagnosis)
    focus=load_focus(state.with_suffix(".focus.json"),groups)
    token=secrets.token_urlsafe(24)
    fingerprint=sha_bytes(dump(groups).encode())
    if state.is_symlink():
        raise ValueError("审核数据库不能使用符号链接")
    state.touch(mode=0o600,exist_ok=True)
    if state.is_symlink() or state.stat().st_mode & 0o077:
        raise ValueError("审核数据库须为仅当前用户可访问的本地文件")
    with connect(state) as db:
        db.execute("CREATE TABLE IF NOT EXISTS meta(id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO meta VALUES(1,?)",(fingerprint,))
        if db.execute("SELECT fingerprint FROM meta WHERE id=1").fetchone()[0]!=fingerprint:
            raise ValueError("数据库绑定不同数据集，改用新数据库路径")
        db.execute("CREATE TABLE IF NOT EXISTS review (collection TEXT, sample TEXT, payload TEXT, PRIMARY KEY(collection,sample))")
        db.execute("""CREATE TABLE IF NOT EXISTS review_history(
                   sequence INTEGER PRIMARY KEY, collection TEXT, sample TEXT, action TEXT, payload TEXT,
                   recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)

    @app.middleware("http")
    async def local_only(request:Request,next_handler):
        if request.headers.get("host") not in {f"127.0.0.1:{port}",f"localhost:{port}"}:
            return Response(status_code=403)
        response=await next_handler(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["Content-Security-Policy"]="default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.get("/")
    def page():
        return HTMLResponse((WEB/"index.html").read_text().replace("@ACCESS@",token))

    @app.get("/workbench.js")
    def js():
        return FileResponse(WEB/"workbench.js",media_type="text/javascript")

    @app.get("/style.css")
    def css():
        return FileResponse(WEB/"style.css",media_type="text/css")

    def access(collection,key):
        if not secrets.compare_digest(key or "",token) or collection not in groups:
            raise HTTPException(403)
        return groups[collection]

    def load_saved(collection):
        with connect(state) as db:
            return {row["sample"]:json.loads(row["payload"]) for row in
                    db.execute("SELECT sample,payload FROM review WHERE collection=?",(collection,))}

    @app.get("/api/collections")
    def collections(x_review_token:str=Header("")):
        access(next(iter(groups)),x_review_token)
        return {"groups":list(groups),"topics":TOPICS}

    @app.get("/api/{collection}/list")
    def listing(collection:str,x_review_token:str=Header("")):
        cases=access(collection,x_review_token)
        saved=load_saved(collection)
        flagged=focus.get(collection, ())
        return [{"id":ident,"focus":ident in flagged,"title":case.get("title",case.get("family",case.get("blind_session",ident))),
                 "kind":case.get("kind",""),"difficulty":case.get("difficulty",""),
                 "status":saved.get(ident,{}).get("review_status",case.get("review_status",
                            "mechanical_excluded" if collection=="samples" and case["quality"]["status"]!="mechanical_pass"
                            else "draft_unreviewed")),
                 "eligible":(collection!="samples" or case["quality"]["status"]=="mechanical_pass")
                            and case.get("review_status")!="excluded_development"} for ident,case in cases.items()]

    @app.get("/api/{collection}/case/{ident}")
    def read(collection:str,ident:str,x_review_token:str=Header("")):
        cases=access(collection,x_review_token)
        if ident not in cases:
            raise HTTPException(404)
        case=portable(cases[ident],collection)
        if collection=="blind":
            sequence=[r for r in cases.values() if r["blind_session"]==case["blind_session"] and int(r["turn"])<=int(case["turn"])]
            case=dict(case,sequence=sorted(sequence,key=lambda x:int(x["turn"])))
        return {"case":case,"review":load_saved(collection).get(ident,DEFAULT_REVIEW)}

    @app.put("/api/{collection}/case/{ident}")
    def update(collection:str,ident:str,body:dict,x_review_token:str=Header("")):
        cases=access(collection,x_review_token)
        if ident not in cases:
            raise HTTPException(404)
        try:
            values=validate(collection,cases[ident],body.get("values"),body.get("action"))
        except (ValueError,TypeError,KeyError) as error:
            raise HTTPException(422,str(error)) from None
        with connect(state) as db:
            db.execute("BEGIN IMMEDIATE")
            line=db.execute("SELECT payload FROM review WHERE collection=? AND sample=?",(collection,ident)).fetchone()
            prior=json.loads(line[0]) if line else DEFAULT_REVIEW
            if prior["revision"]!=body.get("revision"):
                raise HTTPException(409,"本条在其他窗口已修改，请重新加载")
            values["revision"]=prior["revision"]+1
            payload=dump(values)
            db.execute("INSERT OR REPLACE INTO review VALUES(?,?,?)",(collection,ident,payload))
            db.execute("INSERT INTO review_history(collection,sample,action,payload) VALUES(?,?,?,?)",
                       (collection,ident,body["action"],payload))
        return values

    @app.get("/api/{collection}/export/{fmt}")
    def export(collection:str,fmt:str,x_review_token:str=Header("")):
        from .workbooks import excel
        cases=access(collection,x_review_token)
        rows=export_rows(collection,cases,load_saved(collection),folder/"人工初标工作表.csv" if folder else None)
        if fmt=="history":
            with connect(state) as db:
                history=[dict(row) for row in db.execute("SELECT * FROM review_history WHERE collection=?",(collection,))]
            return Response(dump(history),media_type="application/json")
        fields=list(dict.fromkeys(k for r in rows for k in r))
        if fmt=="json":
            return Response(dump(rows),media_type="application/json")
        if fmt=="xlsx":
            return Response(excel(fields,rows),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if fmt=="csv":
            stream=StringIO(newline="")
            writer=csv.DictWriter(stream,fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
            return Response(stream.getvalue().encode("utf-8-sig"),media_type="text/csv; charset=utf-8")
        raise HTTPException(404)

    return app


def main():
    import uvicorn
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("candidates","state","induction","blind","diagnosis"):
        parser.add_argument("--"+name,type=Path,required=name=="state")
    parser.add_argument("--port",type=int,default=18767)
    args=parser.parse_args()
    os.umask(0o077)
    args.state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    app=create_app(args.candidates,args.state,args.port,args.induction,args.blind,args.diagnosis)
    uvicorn.run(app,host="127.0.0.1",port=args.port,access_log=False)


if __name__=="__main__":
    main()
