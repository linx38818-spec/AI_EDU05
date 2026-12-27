"""Local post-scoring. Only call after all comparisons or a stop."""
from collections import Counter,defaultdict
import csv
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json
from math import ceil
from statistics import mean

from packages.programming.verification import KINDS
from packages.programming.hypothesis import PROBES
from .stage10.corpus import dump,read_rows,sha_bytes


def price(event):
    if event["event"]!="response":
        return None
    obj=json.loads(event["body_text"])
    u=obj.get("usage",{})
    hit,miss,out=(u.get(k) for k in ("prompt_cache_hit_tokens","prompt_cache_miss_tokens","completion_tokens"))
    if not all(type(x) is int and x>=0 for x in (hit,miss,out)) or hit+miss!=u.get("prompt_tokens"):
        return None
    t=datetime.fromisoformat(event["recorded_at"]).astimezone(timezone(timedelta(hours=8)))
    peak=t.weekday()<5 and (9<=t.hour<12 or 14<=t.hour<18)
    return (hit*Decimal("0.02")+miss+out*4)*(2 if peak else 1)/1_000_000


def probes(row):
    events=[]
    for step in row["steps"]:
        kind=step["kind"]
        if kind=="model_result" and step.get("hypothesis_id"):
            events.append(dict(probe=step["hypothesis_id"],applied=False,supported=False,reason="interrupted"))
        elif events and kind=="isolated_copy":
            events[-1]["applied"]=True
        elif events and kind=="verification" and step["reason"] not in ("model_abstained","candidate_limit"):
            events[-1].update(reason=step["reason"],supported=step["status"]=="supported")
            if step["reason"]=="syntax_observed":
                events[-1]["applied"]=True
    return events


def ratio(a,b):
    return round(a/b,5) if b else None


def summary(rows):
    n=len(rows)
    v=Counter()
    for r in rows:
        v.update(r["verdicts"])
    calls=[u for r in rows for u in r["usage"]]
    times=sorted(r["latency_ms"] for r in rows)
    events=[p for r in rows for p in probes(r)]
    corrections=[(step["from_line"] in r["expected"]["lines"],step["to_line"] in r["expected"]["lines"])
                 for r in rows for step in r["steps"] if step["kind"]=="candidate_reanchored"]
    output=dict(n=n,counts=dict(v),rates={k:ratio(v[k],n) for k in v},
                root_human=None,strict_given_verified=ratio(v["strict_match"],v["verified"]),
                selected=len(events),applied=sum(p["applied"] for p in events),
                applied_rate=ratio(sum(p["applied"] for p in events),len(events)),
                unique_probes=len({p["probe"] for p in events}),
                new_probe_count=sum(p["probe"] not in PROBES for p in events),
                correction_count=len(corrections),corrected=sum(not a and b for a,b in corrections),
                damaged=sum(a and not b for a,b in corrections),
                correction_rate=ratio(sum(not a and b for a,b in corrections),len(corrections)),
                p95_ms=times[ceil(.95*n)-1],mean_ms=round(mean(times),2),
                wall_p95_ms=sorted(r["wall_ms"] for r in rows)[ceil(.95*n)-1],
                over_8s=sum(t>8000 for t in times),
                failures=dict(Counter(f for r in rows for f in r["failures"])),
                calls=len(calls),tools=sum(len(r["tool_order"]) for r in rows),
                tokens_in=sum(u["tokens_in"] for u in calls),tokens_out=sum(u["tokens_out"] for u in calls))
    for k in ("metered_estimate","peak_estimate"):
        values=[r[k] for r in rows]
        total=sum(Decimal(x) for x in values) if all(x is not None for x in values) else None
        output[k]=str(total) if total is not None else None
        output[k+"_mean"]=str(round(total/n,8)) if total is not None else None
    return output


def table(path, data, fields=None):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        out=csv.DictWriter(f,fieldnames=fields or list(data[0]))
        out.writeheader()
        out.writerows(data)


def report(folder):
    rows=read_rows(folder/"runs.jsonl")
    if not rows:
        return
    modes={r["mode"] for r in rows}
    if len(modes)!=1:
        raise ValueError("禁止混合真实与离线结果")
    live=modes=={"real_development"}
    billing=defaultdict(list)
    if live:
        for e in read_rows(folder/"model_wire.private.jsonl"):
            if e["event"]!="request":
                try:
                    value=price(e)
                except (ValueError,KeyError,TypeError):
                    value=None
                billing[e["run_id"]].append(value)
    groups,details,review=defaultdict(list),[],[]
    for r in rows:
        prices=billing[r["run_id"]]
        r["metered_estimate"]=str(sum(prices)) if prices and len(prices)==len(r["usage"]) and None not in prices else None
        r["peak_estimate"]=str(sum(Decimal(u["estimated_cost"]) for u in r["usage"])) if (
            live and r["usage"] and all(u.get("estimated_cost") for u in r["usage"])) else None
        key="/".join(r[k] for k in ("phase","agent","verifier"))
        for k in (key,key+"/type/"+r["expected"]["kind"],key+"/attempts/"+str(len(r["candidates"]))):
            groups[k].append(r)
        ps=probes(r)
        v=r["verdicts"]
        details.append(dict(cell=key,id=r["task"],kind=r["expected"]["kind"],**v,
            proposed=dump(r["candidates"]),result=dump(r["prediction"]),
            reasons=dump([p["reason"] for p in ps]),errors=dump(r["failures"]),
            ms=r["latency_ms"],calls=len(r["usage"]),estimate=r["metered_estimate"]))
        if v["verified"]:
            review.append(dict(blind_id=sha_bytes(r["run_id"].encode())[:16],task=r["task"],
                line=r["prediction"]["line"],hypothesis=next((p["probe"] for p in ps if p["supported"]),""),
                evidence=dump([s.get("cases") for s in r["steps"] if s.get("cases")]),
                human_root_match="",reason=""))
    table(folder/"逐次结果.csv",details)
    table(folder/"失败与待查.csv",[d for d in details if not d["strict_match"] or d["errors"]!="[]"],list(details[0]))
    template=folder/"根因盲审空表.csv"
    if review and not template.exists():
        table(template,sorted(review,key=lambda x:x["blind_id"]))
    stats={k:summary(g) for k,g in groups.items()}
    (folder/"metrics.json").write_text(dump(dict(mode=rows[0]["mode"],cells=stats,total_cost_only={
        k:v for k,v in summary(rows).items() if k in ("calls","tokens_in","tokens_out","metered_estimate","peak_estimate")})))
    name="真实 DeepSeek 开发预实验" if live else "离线 Mock 流程检查"
    lines=["# "+name,"","仅报告本次实际记录。每个条件的分母包括失败。指标按开发草案评分，根因人工一致率待复核。",
           "","|批次 / 编排 / 验证器|运行|首选行对|工具支持行对|验证数|行与类别均对 / 已验证|适用 / 尝试|P95 ms|按用量估算元|",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    use=[]
    recorded_probes={p["probe"] for row in rows for p in probes(row)}
    for k,g in sorted(groups.items()):
        if k.count("/")!=2:
            continue
        m=stats[k]
        c=m["counts"]
        lines.append(f'|{k}|{m["n"]}|{c["candidate_location"]}|{c["location_match"]}|{c["verified"]}|'
                     f'{c["strict_match"]}/{c["verified"]}|{m["applied"]}/{m["selected"]}|{m["p95_ms"]}|{m["metered_estimate"] or "无"}|')
        for probe in sorted(set(KINDS) | recorded_probes):
            attempted=[p for r in g for p in probes(r) if p["probe"]==probe]
            use.append(dict(cell=k,probe=probe,legacy=probe in PROBES,attempts=len(attempted),
                            applied=sum(p["applied"] for p in attempted),supported=sum(p["supported"] for p in attempted)))
    table(folder/"探针利用.csv",use)
    lines+=["","适用指已生成并提交隔离副本或得到语法双证据。行与类别相符只用于筛查，人工根因一致率另算。",
            "P95 采用向上取整的顺序统计量。metrics.json 另列含 MCP 冷启动的 wall_p95_ms、位置修正及尝试次数分层。",
            "两次候选与单次候选按实际路径分层，存在题目难度差异，不能据此推断因果关系。",
            "按用量估算使用响应时间和缓存明细，工作日按周一至周五计算，未单列法定假期。以供应商账单为准。"]
    (folder/"对照报告.md").write_text("\n".join(lines)+"\n")
    (folder/"SHA256.txt").write_text("".join(f"{sha_bytes(p.read_bytes())}  {p.name}\n"
        for p in sorted(folder.iterdir()) if p.is_file() and p.name!="SHA256.txt"))
