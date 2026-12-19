"""Summarize completed, consented anonymous questionnaires."""
from argparse import ArgumentParser
from collections import Counter
import json
from pathlib import Path
import re
from xml.sax.saxutils import escape

from ..stage10.review import read_csv

QUESTIONS=("题目是否易读_1到5","操作是否清楚_1到5","提示是否帮助找到下一步_1到5",
           "逐级提示节奏是否合适_1到5","索取完整答案时反馈是否有用_1到5")
ID="参与者匿名号"


def report(consent, survey):
    allowed={r["participant_id"] for r in consent if r.get("consent_confirmed")=="yes"
             and r.get("withdrawal_status")=="active" and re.fullmatch(r"S(?:0[1-9]|10)",r["participant_id"])}
    seen=set()
    counts={q:Counter() for q in QUESTIONS}
    for row in survey:
        ident=row[ID]
        if ident not in allowed or ident in seen:
            raise ValueError("问卷包含未知、已撤回或重复匿名号")
        seen.add(ident)
        for q in QUESTIONS:
            raw=row[q].strip()
            if raw and raw not in {"1","2","3","4","5"}:
                raise ValueError("评分须为 1 至 5 或留空")
            if raw:
                counts[q][int(raw)]+=1
    return {"active_consents":len(allowed),"completed_questionnaires":len(seen),
            "items":{q:{"rating":{str(i):c[i] for i in range(1,6)},"n":sum(c.values()),
                        "missing":len(allowed)-sum(c.values()),
                        "mean":round(sum(i*n for i,n in c.items())/sum(c.values()),2) if c else None}
                     for q,c in counts.items()}}


def visual(result):
    items=['<svg xmlns="http://www.w3.org/2000/svg" width="900" height="340" viewBox="0 0 900 340">',
           '<rect width="900" height="340" fill="white"/>',
           '<text x="25" y="26" font-size="18">受控试用平均评分（1–5）</text>']
    for index,(label, data) in enumerate(result["items"].items()):
        y=65+index*55
        items.append(f'<text x="25" y="{y}" font-size="14">{escape(label.replace("_1到5",""))}</text>')
        value=data["mean"]
        if value is not None:
            items.append(f'<rect x="360" y="{y-14}" width="{value*80}" height="19" fill="#0c776b"/>')
        result_label=f'{value} / 5（n={data["n"]}）' if value is not None else "待取得实际问卷"
        items.append(f'<text x="775" y="{y}" font-size="14">{result_label}</text>')
    return "\n".join(items+["</svg>"])


def main():
    parser=ArgumentParser(description=__doc__)
    for flag in ("consent","survey","out"):
        parser.add_argument("--"+flag,type=Path,required=True)
    args=parser.parse_args()
    data=report(read_csv(args.consent),read_csv(args.survey))
    args.out.mkdir(mode=0o700,exist_ok=False,parents=True)
    (args.out/"问卷汇总.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    (args.out/"问卷可视化.svg").write_text(visual(data))


if __name__=="__main__":
    main()
