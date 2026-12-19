"""Generate an independent mentor review pack without student or model labels."""
import argparse
import csv
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .workbooks import excel


EMPTY_FIELDS=("review_status","reviewer_id","reviewed_at","kind_final","lines_final",
              "knowledge_final","root_cause_final","evidence","dispute")
PUBLIC_FIELDS=("id","statement","difficulty","origin","source","reference","hidden_cases","test_findings")


def rows(folder):
    candidates={row["id"]:row for row in
                (json.loads(line) for line in (folder/"候选草案.jsonl").read_text().splitlines())}
    quality={row["id"]:row for row in json.loads((folder/"quality.json").read_text())}
    with (folder/"受控_导师编号映射.csv").open(encoding="utf-8-sig",newline="") as stream:
        mapping=list(csv.DictReader(stream))
    if len(mapping)!=40 or len({m["mentor_id"] for m in mapping})!=40:
        raise ValueError("导师复核名单不完整")
    result=[]
    for mapping_row in mapping:
        candidate=candidates[mapping_row["candidate_id"]]
        tests=quality[candidate["id"]]
        result.append({"id":mapping_row["mentor_id"],"statement":candidate["statement"],"difficulty":candidate["difficulty"],
                       "origin":candidate["provenance"]["kind"],"source":candidate["source"],"reference":candidate["reference"],
                       "hidden_cases":json.dumps(candidate["cases"],ensure_ascii=False),
                       "test_findings":json.dumps({"reference":tests["reference_runtime"],"incorrect":tests["wrong_tests"]}),
                       **dict.fromkeys(EMPTY_FIELDS,"")})
    return result


def word(items):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc=Document()
    section=doc.sections[0]
    section.top_margin=section.bottom_margin=Inches(.6)
    section.left_margin=section.right_margin=Inches(.72)
    normal=doc.styles["Normal"]
    normal.font.name="Arial"
    normal.font.size=Pt(10)
    from docx.oxml import OxmlElement
    for name in ("Normal","Title","Heading 1","Heading 2","Header"):
        style=doc.styles[name]
        props=style.element.get_or_add_rPr()
        fonts=props.rFonts
        if fonts is None:
            fonts=OxmlElement("w:rFonts")
            props.insert(0,fonts)
        for key in ("eastAsiaTheme","asciiTheme","hAnsiTheme","cstheme"):
            fonts.attrib.pop(qn("w:"+key),None)
        fonts.set(qn("w:eastAsia"),"Noto Sans CJK SC")
    normal.paragraph_format.space_after=Pt(5)
    section.header.paragraphs[0].text="AI_EDU05  ·  独立复核材料"
    doc.add_heading("编程错误样本独立复核",0)
    doc.add_paragraph("40 例按错误类型与难度从不同题族抽取。请独立判断根因、行号、知识点及分类，并选择是否纳入。编号 M01–M40 便于回访。复核遇到规格歧义、用例不够、难度差异或疑似重复时，可直接记录争议。")
    doc.add_paragraph("语法错误为无法解析。逻辑错误为可运行但结果不符。边界错误优先根据触发条件归类。运行时错误请记录合法输入与异常触发点。根因行号在错版中从 1 开始。")
    doc.add_paragraph("Excel 与 CSV 中末尾的人工栏保留空白。review_status 填 approved_human 表示确认，或填 rejected_human、disputed。日期使用 YYYY-MM-DD。知识点与行号填写 JSON 数组。请先单独完成，再进行对照与争议讨论。")
    doc.add_paragraph("公开样本来自 QuixBugs 公开算法缺陷基准，许可随包附送。另一类为构造教学示例。本包含参考程序及验证用例，请用于审核。")
    for row in items:
        doc.add_page_break()
        heading=doc.add_heading(row["id"]+"  /  "+row["difficulty"],1)
        heading.runs[0].font.color.rgb=RGBColor.from_string("1C4854")
        doc.add_paragraph(row["statement"])
        for label,key in (("错误代码（带行号）","source"),("参考修复","reference")):
            doc.add_heading(label,2)
            block=doc.add_paragraph()
            block.paragraph_format.space_after=Pt(3)
            block.paragraph_format.line_spacing=Pt(9.5)
            source=row[key].rstrip().splitlines()
            value="\n".join(f"{i:02d}  {line}" for i,line in enumerate(source,1)) if key=="source" else "\n".join(source)
            run=block.add_run(value)
            run.font.name="Menlo"
            run.font.size=Pt(8)
        doc.add_paragraph("真实 Docker 判定 "+row["test_findings"])
        doc.add_paragraph("用例详情见表格 hidden_cases 列。")
        doc.add_paragraph("类别 __________  根因行号 __________  知识点 __________")
        doc.add_paragraph("错误根因与验证证据 ____________________________________________")
        doc.add_paragraph("建议纳入 / 排除 / 争议：____________________________________________")
    result=BytesIO()
    doc.save(result)
    return result.getvalue()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-folder",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    items=rows(args.candidate_folder)
    args.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    fields=PUBLIC_FIELDS+EMPTY_FIELDS
    with (args.out/"导师40例_独立复核.csv").open("x",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=fields)
        writer.writeheader()
        writer.writerows(items)
    (args.out/"导师40例_独立复核.json").write_text(json.dumps(items,ensure_ascii=False,indent=2)+"\n")
    (args.out/"导师40例_独立复核.xlsx").write_bytes(excel(fields,items))
    (args.out/"导师40例_独立复核.docx").write_bytes(word(items))
    (args.out/"QuixBugs-MIT-LICENSE.txt").write_bytes((args.candidate_folder/"QuixBugs-MIT-LICENSE.txt").read_bytes())
    bundle=args.out.with_suffix(".zip")
    with ZipFile(bundle,"x",compression=ZIP_DEFLATED) as package:
        for filename in sorted(args.out.iterdir()):
            package.write(filename,filename.name)


if __name__=="__main__":
    main()
