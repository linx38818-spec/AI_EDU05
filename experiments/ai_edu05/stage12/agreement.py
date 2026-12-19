"""Compare independent, time-bounded reviews and retain provenance of all pairs."""
import argparse
from collections import Counter
import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from ..stage10.review import read_csv
from ..stage10.corpus import TOPICS, read_rows

FIELDS={"错误类型":"kind_final","根因行号":"lines_final","主知识点":"knowledge_final"}
ARRAY_FIELDS={"lines_final","knowledge_final"}
HUMAN="approved_human"
ID_SET={f"M{i:02d}" for i in range(1,41)}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def xlsx_rows(path):
    with ZipFile(path) as book:
        data=ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    cells=[["".join(t.text or "" for t in cell.findall(".//{*}t"))
             for cell in row.findall("{*}c")] for row in data.findall(".//{*}row")]
    return [dict(zip(cells[0],r,strict=True)) for r in cells[1:]]


def docx_review(path):
    with ZipFile(path) as document:
        data=ET.fromstring(document.read("word/document.xml"))
    paragraphs=["".join(t.text or "" for t in para.findall(".//{*}t")) for para in data.findall(".//{*}p")]
    results={}
    current=None
    for text in paragraphs:
        match=re.match(r"^(M[0-9]{2})\s*/\s*",text)
        if match:
            current=match.group(1)
            results[current]={}
        match=re.match(r"^类别\s+(\S+)\s+根因行号\s+(\[[^\]]+\])\s+知识点\s+(\[[^\]]+\])$",text)
        if match and current:
            results[current].update(dict(zip(FIELDS.values(),match.groups(),strict=True)))
        if current and text.startswith("错误根因与验证证据"):
            root,sep,evidence=text.partition(" ｜验证证据：")
            if sep:
                results[current]["root_cause_final"]=root.removeprefix("错误根因与验证证据：")
                results[current]["evidence"]=evidence
    return results


def write_csv(path, rows, fields):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def comparison_value(row, field, normalized):
    raw=row[field]
    if field=="knowledge_final":
        primary=json.loads(raw)[0]
        return primary.strip().casefold() if normalized else primary
    if not normalized:
        return raw
    if field=="lines_final":
        return json.dumps(sorted(set(int(v) for v in json.loads(raw))),separators=(",",":"))
    return raw.strip().casefold()


def statistics(pairs):
    n=len(pairs)
    labels=sorted({l for p in pairs for l in p})
    matrix=Counter(pairs)
    left,right=Counter(a for a,b in pairs),Counter(b for a,b in pairs)
    match=sum(a==b for a,b in pairs)
    expected=Fraction(sum(left[k]*right[k] for k in labels),n*n) if n else None
    observed=Fraction(match,n) if n else None
    kappa=(observed-expected)/(1-expected) if n and expected!=1 else None
    return ({"n":n,"matching":match,"observed":float(observed) if n else None,
             "chance":float(expected) if n else None,"kappa":float(kappa) if kappa is not None else None},
            labels,matrix)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--before-utc",default="2026-12-18 05:00:10")
    args=p.parse_args()
    a=args.archive
    files={ext:next(a.glob("*已复核."+ext)) for ext in ("xlsx","csv","json","docx")}
    mentor=read_csv(files["csv"])
    xlsx=xlsx_rows(files["xlsx"])
    js=json.loads(files["json"].read_text())
    doc=docx_review(files["docx"])
    assert len(mentor)==40 and set(doc)==ID_SET
    assert mentor==xlsx
    assert [r["id"] for r in mentor]==[f"M{i:02d}" for i in range(1,41)]
    assert len(js)==40 and len({r["id"] for r in js})==40
    mapping={r["mentor_id"]:r["candidate_id"] for r in read_csv(a/"受控_导师编号映射.csv")}
    assert mapping.keys()==ID_SET and len(set(mapping.values()))==40
    data={r["id"]:r for r in read_rows(a/"候选草案.jsonl")}
    quality={r["id"]:r for r in json.loads((a/"quality.json").read_text())}
    cross_format_diffs=[]
    for m,j in zip(mentor,js,strict=True):
        ident=m["id"]
        case=data[mapping[ident]]
        record=quality[case["id"]]
        assert {key:json.loads(value) if key in ARRAY_FIELDS else value or None for key,value in m.items()} == {
            key:(val or None) for key,val in j.items()
        }
        assert m["review_status"]==HUMAN and m["reviewed_at"]=="2026-12-18"
        assert all(m[k]==case[k] for k in ["source","reference","statement","difficulty"])
        assert m["origin"]==case["provenance"]["kind"] and json.loads(m["hidden_cases"])==case["cases"]
        assert json.loads(m["test_findings"])=={"reference":record["reference_runtime"],"incorrect":record["wrong_tests"]}
        assert max(json.loads(m["lines_final"]))<=len(case["source"].splitlines())
        assert set(json.loads(m["knowledge_final"]))<=TOPICS.keys()
        for key,value in doc[ident].items():
            equal=json.loads(value)==json.loads(m[key]) if key in ARRAY_FIELDS else value==m[key]
            if not equal:
                cross_format_diffs.append({"id":ident,"field":key,"xlsx_csv":m[key],"word":value})
    receipt={}
    for path in a.glob("本人审核_代理代录*.jsonl"):
        for entry in read_rows(path):
            if entry.get("event")=="confirmed_on_user_instruction" and entry["group"]=="samples":
                receipt[entry["id"]]=entry
    history={}
    database=a/"本人审核_收件时只读快照.sqlite"
    with sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True) as db:
        for i,v,d,act in db.execute("""SELECT sample,payload,recorded_at,action FROM review_history
          WHERE collection='samples' AND recorded_at<? ORDER BY sequence""",(args.before_utc,)):
            history[i]=(json.loads(v),d,act)
    out=args.out
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    comparison=[]
    sets={"独立于导师的人审26例":[],"仅AI初标14例":[]}
    for m in mentor:
        ident=m["id"]
        candidate=mapping[ident]
        s,at,acted=history[candidate]
        row={"导师编号":ident,"候选编号":candidate,"来源":m["origin"],"难度":m["difficulty"],
             "对照性质":"已由本人核对并授权代录" if s["review_status"]==HUMAN else "仅AI初标",
             "学生记录时间UTC":at,"学生最后动作":acted,"导师复核日期":m["reviewed_at"],
             "学生原根因":s["root_cause_final"],"教师根因":m["root_cause_final"],
             "学生原证据":s["evidence"],"教师证据":m["evidence"],"导师备注":m["dispute"]}
        if s["review_status"]==HUMAN and candidate in receipt:
            original_fields={k:s[k] for k in ("kind_final","lines_final","knowledge_final","root_cause_final",
                                               "evidence","dispute","similarity_decision","reviewer_id")}
            assert receipt[candidate]["revision"]==s["revision"]
            assert receipt[candidate]["fields_sha256"]==hashlib.sha256(json.dumps(original_fields,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        elif s["review_status"]==HUMAN:
            row["对照性质"]="本人确认"
        differences=[]
        for label,field in FIELDS.items():
            row["学生原"+label]=s[field]
            row["教师原"+label]=m[field]
            row[label+"原始一致"]=comparison_value(s,field,False)==comparison_value(m,field,False)
            row[label+"规范一致"]=comparison_value(s,field,True)==comparison_value(m,field,True)
            if not row[label+"规范一致"]:
                differences.append(label)
        row["实际分歧"]="、".join(differences)
        row["讨论后共识"]="待讨论" if differences else "尚无讨论裁定"
        comparison.append(row)
        sets["独立于导师的人审26例" if s["review_status"]==HUMAN else "仅AI初标14例"].append((s,m))
    assert [len(x) for x in sets.values()]==[26,14]
    stats={}
    for population,pairs in sets.items():
        stats[population]={}
        for label,field in FIELDS.items():
            stats[population][label]={}
            for level,normalized in (("原始",False),("规范",True)):
                measures,categories,matrix=statistics(
                    [(comparison_value(s,field,normalized),comparison_value(m,field,normalized)) for s,m in pairs])
                stats[population][label][level]=measures
                if population=="独立于导师的人审26例":
                    axis="学生行_导师列"
                    write_csv(out/f"混淆矩阵_{label}_{level}.csv",
                              [{axis:a,**{b:matrix[a,b] for b in categories}} for a in categories],[axis,*categories])
    write_csv(out/"40例逐条对照.csv",comparison,list(comparison[0]))
    actual=[r for r in comparison if r["实际分歧"] and r["对照性质"]!="仅AI初标"]
    draft=[r for r in comparison if r["实际分歧"] and r["对照性质"]=="仅AI初标"]
    write_csv(out/"双方确认实际分歧.csv",actual,list(comparison[0]))
    write_csv(out/"AI草稿与导师差异.csv",draft,list(comparison[0]))
    note_ids={m["id"] for m in mentor if m["dispute"]}
    report={"before_utc":args.before_utc,"teacher_review_date":"2026-12-18",
            "teacher_approvals":40,"teacher_notes":sorted(note_ids),
            "paired_mismatch_ids":[r["导师编号"] for r in actual],
            "draft_mismatch_ids":[r["导师编号"] for r in draft],
            "notes_intersect_paired_mismatch":sorted(note_ids & {r["导师编号"] for r in actual}),
            "paired_sources":dict(Counter(r["来源"] for r in comparison if r["对照性质"]!="仅AI初标")),
            "teacher_sources":dict(Counter(r["origin"] for r in mentor)),
            "teacher_difficulty":dict(Counter(r["difficulty"] for r in mentor)),
            "teacher_kinds":dict(Counter(r["kind_final"] for r in mentor)),
            "cross_format_differences":cross_format_diffs,
            "post_discussion_consensus":None,"statistics":stats}
    (out/"统计.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
