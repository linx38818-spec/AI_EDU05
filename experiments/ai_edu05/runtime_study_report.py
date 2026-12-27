"""Aggregate observations after a run. Development labels are scored locally."""
from collections import Counter,defaultdict

from .pilot_report import probes,report as common_report,table
from .stage10.corpus import dump,read_rows


def report(folder):
    rows=read_rows(folder/"runs.jsonl")
    if any(r["mode"]!="real_development" for r in rows):
        raise ValueError("仅合并本次真实模型记录")
    common_report(folder)
    groups=defaultdict(list)
    failures=[]
    for row in rows:
        cell=(row["phase"],row["agent"],row["verifier"],row["exception"] or row["expected"]["kind"])
        groups[cell].append(row)
        if not row["verdicts"]["strict_match"] or row["failures"]:
            traces=[c for step in row["steps"] if step["kind"]=="observation"
                    for c in step.get("cases",[]) if c["status"]!="passed"]
            failures.append(dict(phase=cell[0],agent=cell[1],verifier=cell[2],category=cell[3],task=row["task"],
                expected_lines=str(row["expected"]["lines"]),proposed=dump(row["candidates"]),
                prediction=dump(row["prediction"]),observations=dump(traces),
                reasons=dump([p["reason"] for p in probes(row)]),other_errors=dump(row["failures"])))
    detail=[]
    for key,group in sorted(groups.items()):
        v=Counter()
        for row in group:
            v.update(row["verdicts"])
        events=[p for row in group for p in probes(row)]
        detail.append(dict(phase=key[0],agent=key[1],verifier=key[2],category=key[3],n=len(group),
                           candidate_match=v["candidate_location"],supported_location=v["location_match"],
                           verified=v["verified"],strict_match=v["strict_match"],probes=len(events),
                           probes_applied=sum(p["applied"] for p in events)))
    table(folder/"分异常配对统计.csv",detail)
    if failures:
        table(folder/"专项失败案例.csv",failures)
    counts=Counter((r["phase"],r["agent"],r["verifier"]) for r in rows)
    lines=["# 运行时专项结果口径","",
           "开发 14 题、专项验证 21 题、非运行时回归 15 题。每道题有新旧两种验证器与两种编排的四次运行。",
           "真实专项验证的分母按 21 题/条件固定。只有完整运行结果才能判断 80% 门槛，对应至少 17/21 次正确支持。",
           "独立人工根因一致率仍待盲审，行号和类别的草案自动一致率另列。",
           "", "|批次|编排|验证器|实际运行|","|---|---|---|---:|"]
    lines += ["|"+"|".join((*key,str(count)))+"|" for key,count in sorted(counts.items())]
    lines += ["","- [按异常分层统计](分异常配对统计.csv)","- [总体指标](对照报告.md)",
              "- [盲审空表](根因盲审空表.csv)",""]
    (folder/"运行时专项统计说明.md").write_text("\n".join(lines))
