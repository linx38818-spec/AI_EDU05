"""Generate a reviewed candidate revision without rewriting previous artifacts."""
import argparse
import ast
from collections import Counter
from copy import deepcopy
import csv
import inspect
import json
from pathlib import Path
import re
import shutil
import subprocess

from ..stage10.corpus import dump, execute_checks, jsonl, read_rows, sha_bytes, static_issues
from packages.programming.question_bank import JsonQuestionBank
from ..stage10.review import read_csv

SUPPLEMENTAL_CASES = {
    "s-43-boundary": {"id":"p4","stdin":"[[3,3],[3]]\n","stdout":"1\n"},
    "s-08-runtime": {"id":"p3","stdin":"[0,-4]\n","stdout":"[0, -4]\n"},
}
NUMBERED_SYNTAX = {"M10","M11","M20","M21","M30","M31","M39","M40"}


def text_blocks(path):
    root = ast.parse(path.read_text(encoding="utf-8"))
    blocks=[]
    for node in root.body:
        if (isinstance(node,ast.Expr) and isinstance(node.value,ast.Constant)
                and isinstance(node.value.value,str)):
            blocks.append(inspect.cleandoc(node.value.value))
    return "\n\n".join(blocks)


def documented_contract(root,row):
    prov=row["provenance"]
    primary=root/prov["code_path"]
    if sha_bytes(primary.read_text(encoding="utf-8").encode())!=prov["source_sha256"]:
        raise ValueError(f'{row["id"]} 源文件摘要不匹配')
    upstream=text_blocks(primary)
    label=re.compile(r"^\s*(Input|Output|Preconditions?|Examples?)\s*:?\s*$",re.M | re.I)
    headings=list(label.finditer(upstream))
    sections={}
    for k,match in enumerate(headings):
        title=match.group(1).lower().rstrip("s")
        if title=="example":
            break
        end=headings[k+1].start() if k+1<len(headings) else len(upstream)
        sections[title]=re.sub(r"\s+"," ",upstream[match.end():end]).strip()
    contract=f'函数签名见错码；参数按其顺序组成一行 JSON 数组。'
    if sections.get("input"):
        contract+=" 原文输入约定 "+sections["input"]
    if sections.get("precondition"):
        contract+=" 前置条件 "+sections["precondition"]
    output="输出一行 JSON。返回生成器时先转为列表参评。"
    if sections.get("output"):
        output+=" 原文返回约定 "+sections["output"]
    # Historical wrapper preserves order and serializes the upstream return value.
    # Full upstream material is kept in the reviewer-only archive.
    return contract if len(contract)<=400 else row["input_spec"],output if len(output)<=400 else row["output_spec"],{
       "id":row["id"],"source_url":prov["origin"]+"/blob/"+prov["revision"]+"/"+prov["code_path"],
       "source_sha256":prov["source_sha256"],"original_statement":upstream,
       "original_doc_available":bool(upstream),"contract_sections":sections,
    }


def write_candidate_worksheet(old_template, destination, rows, checks):
    by_id={r["id"]:r for r in rows}
    qa={r["id"]:r for r in checks}
    old=read_csv(old_template)
    with destination.open("w",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=list(old[0]))
        writer.writeheader()
        for base in old:
            r=by_id[base["id"]]
            writer.writerow({**base,"kind_draft":r["kind"],"lines_draft":dump(r["lines"]),
                             "knowledge_draft":dump(r["knowledge"]),"root_cause_draft":r["root_cause"],
                             "quality":qa[r["id"]]["status"],"source":r["source"],"reference":r["reference"],
                             "hidden_cases":dump(r["cases"])})


def main():
    p=argparse.ArgumentParser()
    for field in ("original","public","out"):
        p.add_argument("--"+field,type=Path,required=True)
    args=p.parse_args()
    old=args.original
    old_candidates=old/"候选草案.jsonl"
    old_checks=old/"quality.json"
    old_manifest=json.loads((old/"summary.json").read_text())
    if sha_bytes(old_candidates.read_bytes())!=old_manifest["sha256"] or sha_bytes(old_checks.read_bytes())!=old_manifest["quality_sha256"]:
        raise ValueError("基线摘要不匹配")
    rows=read_rows(old_candidates)
    base_checks={r["id"]:r for r in json.loads(old_checks.read_text())}
    mentor_map={r["mentor_id"]:r["candidate_id"] for r in read_csv(old/"受控_导师编号映射.csv")}
    if len(mentor_map)!=40 or len(set(mentor_map.values()))!=40:
        raise ValueError("导师映射异常")
    revision=subprocess.check_output(["/Library/Developer/CommandLineTools/usr/bin/git","-C",str(args.public),
                                     "rev-parse","HEAD"],text=True).strip()
    changes, original_docs=[], []
    by_id={r["id"]:r for r in rows}
    for row in rows:
        before=deepcopy(row)
        if row["provenance"]["kind"]=="public_benchmark":
            if row["provenance"]["revision"]!=revision:
                raise ValueError("QuixBugs checkout 与原材料版本不一致")
            row["input_spec"],row["output_spec"],doc=documented_contract(args.public,row)
            original_docs.append(doc)
            if row["id"]==mentor_map["M24"]:
                row["statement"]="列出 range(a, b) 中按严格递增顺序排列的所有长度为 k 的整数序列。"
            if row["id"]==mentor_map["M35"]:
                row["statement"]="输入一个十进制回文数的数字序列（高位在前），返回下一个更大的回文数的数字序列。"
        if row["id"] in SUPPLEMENTAL_CASES:
            row["cases"].append(SUPPLEMENTAL_CASES[row["id"]])
        if row["id"]==mentor_map["M04"]:
            row["lines"]=[6]
            row["root_cause"]="第 6 行只返回含首元素的子集，遗漏不含首元素的 rest_subsets。第 4 行差异是末尾空格。"
        differences={k:{"before":before[k],"after":row[k]} for k in row if row[k]!=before[k]}
        if differences:
            changes.append({"id":row["id"],"fields":differences})
    dev=[JsonQuestionBank().get(k).incorrect for k in JsonQuestionBank().ids()]
    failures,near=static_issues(rows,dev)
    out=args.out
    out.mkdir(parents=True,mode=0o700,exist_ok=False)
    updated=out/"候选草案.jsonl"
    jsonl(updated,rows)
    jsonl(out/"候选差异.jsonl",changes)
    jsonl(out/"QuixBugs原文与输入输出_受控.jsonl",original_docs)
    jsonl(out/"near_duplicates.jsonl",near)
    mapping=old/"受控_导师编号映射.csv"
    shutil.copyfile(mapping,out/mapping.name)
    shutil.copyfile(args.public/"LICENSE",out/"QuixBugs-MIT-LICENSE.txt")
    print(f"candidates={len(rows)} static_exclusions={len(failures)}",flush=True)
    checks=execute_checks(rows,failures)
    write_candidate_worksheet(old/"人工初标工作表.csv",out/"人工初标工作表.csv",rows,checks)
    quality=out/"quality.json"
    quality.write_text(json.dumps(checks,ensure_ascii=False,indent=2)+"\n")
    new_checks={r["id"]:r for r in checks}
    report_delta=[{"id":i,"before":base_checks[i],"after":r} for i,r in new_checks.items() if r!=base_checks[i]]
    jsonl(out/"Docker质检差异.jsonl",report_delta)
    updated_syntax=[i for i,r in new_checks.items()
                   if "syntax_error" in r.get("wrong_tests",[]) and "runtime_error" in base_checks[i].get("wrong_tests",[])]
    mentor_syntax={k for k,i in mentor_map.items() if i in updated_syntax}
    assert mentor_syntax==NUMBERED_SYNTAX
    approved=[by_id[i] for i,r in new_checks.items() if r["status"]=="mechanical_pass"]
    report={
        "version":"stage12-review-candidate-v1","state":"unfrozen_pending_reconciliation",
        "baseline_candidate_sha256":old_manifest["sha256"],"baseline_quality_sha256":old_manifest["quality_sha256"],
        "candidate_count":len(rows),"mechanical_pass":len(approved),
        "qualified_by_origin":Counter(r["provenance"]["kind"] for r in approved),
        "qualified_by_category":Counter(r["kind"] for r in approved),
        "qualified_families":len({r["family"] for r in approved}),
        "qualifying_changes":[i for i,r in new_checks.items() if r["status"]!=base_checks[i]["status"]],
        "public_documents":len(original_docs),"public_with_original_text":sum(r["original_doc_available"] for r in original_docs),
        "mentor_syntax_status_revisions":sorted(mentor_syntax),"syntax_status_changes":len(updated_syntax),
        "additional_syntax_status_changes":len(updated_syntax)-len(mentor_syntax),
        "sha256":sha_bytes(updated.read_bytes()),"quality_sha256":sha_bytes(quality.read_bytes()),
        "near_duplicates_sha256":sha_bytes((out/"near_duplicates.jsonl").read_bytes()),
    }
    (out/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
