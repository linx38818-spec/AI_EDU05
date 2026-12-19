"""Private comparison of independently returned mentor and student decisions."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from ..stage10.review import read_csv


def compare(mapping, student, mentor, adjudication):
    left={r["id"]:r for r in student if r["review_status"]=="approved_human"}
    right={r["id"]:r for r in mentor if r["review_status"]=="approved_human"}
    resolved={r["id"]:r["root_agrees"] for r in adjudication if r.get("root_agrees") in ("yes","no")}
    rows=[]
    for link in mapping:
        mid=link["mentor_id"]
        a,b=left.get(link["candidate_id"]),right.get(mid)
        if a is None or b is None:
            continue
        row={"id":mid,"category_a":a["kind_final"],"category_b":b["kind_final"],
             "root_a":a["root_cause_final"],"root_b":b["root_cause_final"],
             "knowledge_a":a["knowledge_final"],"knowledge_b":b["knowledge_final"],
             "lines_a":a["lines_final"],"lines_b":b["lines_final"],"root_agrees":resolved.get(mid,"")}
        rows.append(row)
    n=len(rows)
    if not n:
        return {"sampled":len(mapping),"paired":0,"candidates_left":len(mapping),"root_agreement":None}, rows
    a,b=Counter(r["category_a"] for r in rows),Counter(r["category_b"] for r in rows)
    chance=sum(a[k]*b[k] for k in a.keys()|b.keys())/n**2
    category=sum(r["category_a"]==r["category_b"] for r in rows)
    result={"sampled":len(mapping),"paired":n,"candidates_left":len(mapping)-n,"category_agreement":[category,n],
            "cohen_kappa_category":(category/n-chance)/(1-chance) if n>=2 and chance<1 else None}
    for field in ("lines","knowledge"):
        result[field+"_exact_set_match"]=[sum(set(json.loads(r[field+"_a"]))==set(json.loads(r[field+"_b"])) for r in rows),n]
    known=[r for r in rows if r["root_agrees"]]
    result["root_agreement"]=[sum(r["root_agrees"]=="yes" for r in known),len(known)] if known else None
    result["root_pending"]=n-len(known)
    return result,rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for option in ("mapping","student","mentor","out","adjudication"):
        parser.add_argument("--"+option,type=Path,required=option!="adjudication")
    args=parser.parse_args()
    result,rows=compare(read_csv(args.mapping),read_csv(args.student),read_csv(args.mentor),
                        read_csv(args.adjudication) if args.adjudication else [])
    args.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    (args.out/"agreement.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    fields=("id","category_a","category_b","root_a","root_b","knowledge_a","knowledge_b","lines_a","lines_b","root_agrees")
    with (args.out/"对照与分歧.csv").open("x",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


if __name__=="__main__":
    main()
