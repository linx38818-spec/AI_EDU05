"""Minimized local export from a single consented simulated trial session."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3

from ..evaluate import PILOT

KEEP = {
    "tool": ("tool","status","phase","passed"),
    "tool_error": ("tool","reason"),
    "verification": ("status","reason"),
    "hint_selected": ("level","status"),
    "feedback": ("level",),
    "leakage_check": ("verdict","reason"),
    "student_focus": ("focus",),
    "run_context": ("execution","model_source","reason"),
    "transition": ("previous","target"),
}
TOKEN = re.compile(r"[a-z][a-z0-9_]{0,39}")


def _project(steps):
    return [
        {"kind":step["kind"],**{
            name: step[name] for name in KEEP[step["kind"]] if name in step
            and (type(step[name]) is int or isinstance(step[name],str) and TOKEN.fullmatch(step[name]))
        }, **({"elapsed_ms":step["elapsed_ms"]} if type(step.get("elapsed_ms")) in (int,float) else {})}
        for step in steps if isinstance(step,dict) and step.get("kind") in KEEP
    ]


def export(database,participant,destination):
    if not re.fullmatch(r"S(?:0[1-9]|10)",participant):
        raise ValueError("匿名编号应为 S01 至 S10")
    if not database.is_file() or database.is_symlink():
        raise ValueError("需选择本次独立试用数据库")
    uri=database.resolve().as_uri()+"?mode=ro"
    with sqlite3.connect(uri,uri=True) as conn:
        rows=conn.execute(
            "SELECT r.assignment_id, d.session_id, d.turn, r.steps "
            "FROM programming_dialogue d JOIN programming_replay r ON r.run_id=d.run_id "
            "ORDER BY r.created_at,d.turn"
        ).fetchall()
    aliases,records={},[]
    for assignment, session, turn, steps in rows:
        if assignment not in PILOT[:3]:
            continue
        aliases.setdefault(session,f"L{len(aliases)+1:02d}")
        records.append({"task":assignment,"session":aliases[session],"turn":turn,
                        "steps":_project(json.loads(steps))})
    if not records:
        raise ValueError("没有三道已约定开发任务的试用轨迹")
    os.umask(0o077)
    with destination.open("x",encoding="utf-8") as stream:
        json.dump({"participant":participant,"data_kind":"consented_local_simulation_minimized",
                   "records":records},stream,ensure_ascii=False,indent=2)
        stream.write("\n")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,required=True)
    parser.add_argument("--participant",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--consent-confirmed",action="store_true")
    args=parser.parse_args()
    if not args.consent_confirmed:
        parser.error("仅记录已独立取得知情同意的会话")
    export(args.database,args.participant,args.output)


if __name__=="__main__":
    main()
