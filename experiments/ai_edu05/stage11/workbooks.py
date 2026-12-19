"""Portable text-only Excel worksheets, with no formulas or executable links."""
from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile


def excel(fields, rows):
    ns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    tree=ET.Element("worksheet",xmlns=ns)
    view=ET.SubElement(ET.SubElement(tree,"sheetViews"),"sheetView",workbookViewId="0")
    ET.SubElement(view,"pane",ySplit="1",topLeftCell="A2",activePane="bottomLeft",state="frozen")
    columns=ET.SubElement(tree,"cols")
    for index,field in enumerate(fields,1):
        width=55 if field in {"source","reference","statement","evidence","hidden_cases"} else 24
        ET.SubElement(columns,"col",min=str(index),max=str(index),width=str(width),customWidth="1")
    sheet=ET.SubElement(tree,"sheetData")
    for index,values in enumerate([fields]+[[row.get(key,"") for key in fields] for row in rows],1):
        line=ET.SubElement(sheet,"row",r=str(index))
        for value in values:
            cell=ET.SubElement(line,"c",t="inlineStr")
            string=ET.SubElement(ET.SubElement(cell,"is"),"t",{"xml:space":"preserve"})
            string.text=re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]","",str(value))[:32767]
    content={
        "[Content_Types].xml":"""<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Default Extension="xml" ContentType="application/xml"/>
        <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
        <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
        </Types>""",
        "_rels/.rels":"""<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
        </Relationships>""",
        "xl/workbook.xml":f"""<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <sheets><sheet name="人工复核" sheetId="1" r:id="rId1"/></sheets></workbook>""",
        "xl/_rels/workbook.xml.rels":"""<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
        </Relationships>""",
        "xl/worksheets/sheet1.xml":ET.tostring(tree,encoding="utf-8",xml_declaration=True),
    }
    out=BytesIO()
    with ZipFile(out,"w",compression=ZIP_DEFLATED) as book:
        for path,body in content.items():
            book.writestr(path,body)
    return out.getvalue()
