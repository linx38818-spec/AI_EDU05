"""Produce local, auditable tables and figures from a completed experiment."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from xml.etree.ElementTree import Element, SubElement, tostring

from .corpus import sha_bytes
from .evaluate import _frozen_inputs, review_csv, score_diagnosis, summarize_runs, verify_blind, write_json


def strata(rows, expected):
    table=defaultdict(list)
    for row in rows:
        common=(row["kind"],row["group"])
        table[(*common,"all","all")].append(row)
        source=row["source_kind"]
        table[(*common,source,"all")].append(row)
        if row["kind"]=="diagnosis":
            category=expected.get(row["sample"],"unavailable")
            table[(*common,"all",category)].append(row)
            table[(*common,source,category)].append(row)
    return table


def flatten_metrics(key, summary):
    kind,group,source,category=key
    entry=dict(kind=kind,group=group,source=source,error_category=category)
    for name in ("runs","samples","incomplete","failed_or_unresolved","mean_ms","p95_ms","mcp_calls",
                 "model_attempts","tokens_in","tokens_out","estimated_known_cny","estimated_known_cny_per_run",
                 "unknown_usage_requests"):
        entry[name]=summary[name]
    entry["mean_mcp_calls"]=summary["mcp_calls"]/summary["runs"]
    for name,values in {"reproducible":summary["reproducible"],
                        "automated_leak_flags":summary["automated_leak_flags"],**summary["diagnosis"]}.items():
        if isinstance(values,list):
            entry[name+"_n"],entry[name+"_denominator"]=values
    return entry


def chart(path, overall, mode):
    svg=Element("svg",xmlns="http://www.w3.org/2000/svg",viewBox="0 0 760 315",
                role="img")
    SubElement(svg,"title").text=f"Diagnosis comparison ({mode})"
    SubElement(svg,"rect",x="0",y="0",width="760",height="315",fill="#fff")
    font={"font-family":"sans-serif","font-size":"15","fill":"#15222a"}
    def label(x,y,value):
        SubElement(svg,"text",x=str(x),y=str(y),attrib=font).text=value
    label(25,32,f"Diagnosis comparison · {mode}")
    groups=(("deterministic","#196d6c"),("react","#7d4ea7"))
    for j,(group,color) in enumerate(groups):
        SubElement(svg,"rect",x=str(26+j*180),y="48",width="13",height="13",fill=color)
        label(46+j*180,60,group)
    for i,(metric,title) in enumerate((("location","Location"),("category","Error category"),
                                        ("knowledge_primary","Primary knowledge"),("verified","Verified"))):
        y=92+i*51
        label(25,y+11,title)
        for j,(group,color) in enumerate(groups):
            n,total=overall.get(group,{}).get(metric,(0,0))
            width=400*n/total if total else 0
            SubElement(svg,"rect",x="168",y=str(y+j*17),width=f"{width:.2f}",height="12",fill=color)
            label(176+width,y+11+j*17,f"{n}/{total}" if total else "n/a")
    path.write_bytes(tostring(svg,encoding="utf-8",xml_declaration=True))


def timing_chart(path, summary, mode):
    svg=Element("svg",xmlns="http://www.w3.org/2000/svg",viewBox="0 0 760 290",role="img")
    SubElement(svg,"title").text=f"Latency and estimated cost ({mode})"
    SubElement(svg,"rect",x="0",y="0",width="760",height="290",fill="#fff")
    groups=(("deterministic","#196d6c"),("react","#7d4ea7"))

    def label(x,y,content):
        SubElement(svg,"text",x=str(x),y=str(y),attrib={
            "font-family":"sans-serif","font-size":"15","fill":"#15222a"}).text=content

    label(25,30,f"Latency and estimated cost · {mode}")
    for index,(metric,title,scale) in enumerate((("p95_ms","P95 latency, seconds",0.001),
            ("estimated_known_cny_per_run","Known-cost estimate per run, CNY",1))):
        y=68+index*112
        label(25,y,title)
        values=[(group,color,float(summary[group][metric])*scale) for group,color in groups if group in summary]
        unit=max((value for _,_,value in values),default=0) or 1
        for j,(group,color,value) in enumerate(values):
            width=420*value/unit
            label(25,y+35+j*23,group)
            SubElement(svg,"rect",x="170",y=str(y+23+j*23),width=f"{width:.2f}",height="14",fill=color)
            label(178+width,y+35+j*23,f"{value:.4g}")
    path.write_bytes(tostring(svg,encoding="utf-8",xml_declaration=True))


def report(run_dir, output, frozen=None, diagnoses=None, leakage=None, *, development=False):
    result_bytes=(run_dir/"result.json").read_bytes()
    result=json.loads(result_bytes)
    config=result["configuration"]
    rows=result["runs"]
    raw=[json.loads(line) for line in (run_dir/"runs.jsonl").read_text().splitlines()]
    if raw!=rows or len({r["run_id"] for r in rows})!=len(rows):
        raise ValueError("原始逐次输出与结果文件不一致")
    expected={}
    if development:
        if config["partition"]!="development" or config["mode"]=="real" or frozen:
            raise ValueError("开发核验须使用开发分区")
    else:
        if not frozen or config["mode"]!="real" or config["partition"]!="formal_holdout":
            raise ValueError("论文正式报告需要真模型正式数据")
        if sha_bytes((frozen/"freeze.json").read_bytes())!=config["dataset_sha256"]:
            raise ValueError("冻结摘要与运行结果不一致")
        inputs,vault,scenarios,_=_frozen_inputs(frozen)
        expected={k:v["annotation"]["kind"] for k,v in vault.items()}
        planned={(group,"diagnosis",row["id"],repeat) for group in ("deterministic","react")
                 for row in inputs for repeat in (1,2)}
        planned.update((group,"induction",row["id"],1) for group in ("deterministic","react") for row in scenarios)
        got={(r["group"],r["kind"],r["scenario"],r["repeat"]) for r in rows}
        if got!=planned or len(rows)!=1000:
            raise ValueError("正式数据必须含无重复的 800 次诊断及 200 次诱导会话")
    output.mkdir(mode=0o700,parents=True,exist_ok=False)
    mode=config["mode"]
    table=strata(rows,expected)
    metrics=[]
    overall={}
    timings={}
    for key,records in sorted(table.items()):
        summary=summarize_runs(records,replay=mode=="replay",paid=mode in ("real","smoke-real"))
        metrics.append(flatten_metrics(key,summary))
        if key[0]=="diagnosis" and key[2:] == ("all","all"):
            overall[key[1]]=summary["diagnosis"]
            timings[key[1]]=summary
    headings=list(dict.fromkeys(k for r in metrics for k in r))
    review_csv(output/"分来源与类别指标.csv",metrics,headings)
    failures=[{k:r[k] for k in ("run_id","scenario","group","kind","source_kind","repeat","ms","incomplete","failures")}
              for r in rows if r["failures"] or r["incomplete"]]
    for item in failures:
        item["failures"]="; ".join(item["failures"])
    review_csv(output/"失败案例.csv",failures,
               ("run_id","scenario","group","kind","source_kind","repeat","ms","incomplete","failures"))
    reasons=Counter((r["kind"],r["group"],r["source_kind"],reason)
                    for r in rows for reason in set(r["failures"]))
    review_csv(output/"失败原因分布.csv",
               [dict(kind=kind,group=group,source=source,reason=reason,runs=count)
                for (kind,group,source,reason),count in sorted(reasons.items())],
               ("kind","group","source","reason","runs"))
    chart(output/"诊断指标对照.svg",overall,mode)
    timing_chart(output/"延迟与成本对照.svg",timings,mode)
    if diagnoses:
        score_diagnosis(run_dir,diagnoses,output/"诊断人工复核.json")
    if leakage:
        verify_blind(run_dir,leakage,output/"泄露人工盲评.json")
    checks=(("diagnosis","诊断人工复核.json","unknown_verified"),
            ("leakage","泄露人工盲评.json","unknown_scenarios"))
    human={}
    for key,name,unknown_field in checks:
        location=output/name
        data=json.loads(location.read_text()) if location.exists() else None
        details={g:data[g][unknown_field] for g in ("deterministic","react")} if data else None
        human[key]={"unknown_by_group":details,"complete":details is not None and not any(details.values())}
    summary={"mode":mode,"partition":config["partition"],"runs":len(rows),"runs_with_errors":len(failures),
             "frozen_sha256":config.get("dataset_sha256"),"result_sha256":sha_bytes(result_bytes),"human":human}
    write_json(output/"报告依据与人审状态.json",summary)
    evidence_names=("manifest.json","runs.jsonl","runs.csv","checkpoint.json","safety.log","mcp-six.json","model_wire.private.jsonl")
    (output/"本机原始证据校验.txt").write_text("".join(
        f"{sha_bytes((run_dir/name).read_bytes())}  {name}\n" for name in evidence_names if (run_dir/name).is_file()))
    # Human files may leave irrecoverably missing model output as unknown.
    # Keep those unknowns in the report rather than requiring them to be scored "no".
    if not development and diagnoses and leakage:
        (output/"正式冻结清单.json").write_bytes((frozen/"freeze.json").read_bytes())
        archive=output/"论文正式实验结果增补包.zip"
        with ZipFile(archive,"x",compression=ZIP_DEFLATED) as zipfile:
            for path in sorted(output.iterdir()):
                if path!=archive:
                    zipfile.write(path,path.name)
        with ZipFile(archive) as zipfile:
            if zipfile.testzip() is not None:
                raise OSError("论文增补包校验失败")
        (output/"增补包.sha256").write_text(sha_bytes(archive.read_bytes())+"  "+archive.name+"\n")
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("run-dir","out","frozen","diagnoses","leakage"):
        parser.add_argument("--"+name,type=Path,required=name in ("run-dir","out"))
    parser.add_argument("--development-check",action="store_true")
    args=parser.parse_args()
    summary=report(args.run_dir,args.out,args.frozen,args.diagnoses,args.leakage,development=args.development_check)
    print(json.dumps(summary,ensure_ascii=False))


if __name__=="__main__":
    main()
