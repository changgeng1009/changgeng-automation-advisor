"""在新目录生成两份可打开的纯合成工作簿。"""
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from orders import PKG, REL, SS, create_xlsx, element, zip_entry


def write_sheet(target, label, rows, formulas, padded=None, integer_cells=()):
    source = target.with_suffix(".staging.xlsx")
    create_xlsx(source, {label: rows})
    sheet = "xl/worksheets/sheet1.xml"
    try:
        with ZipFile(source) as original, ZipFile(target, "x") as result:
            script = ET.fromstring(original.read(sheet))
            for address, expression, cache in formulas:
                cell = script.find(f".//{SS}c[@r='{address}']")
                cell.clear()
                cell.set("r", address)
                element(cell, "f").text = expression
                if cache is not None:
                    element(cell, "v").text = cache
            if padded:
                cell = script.find(f".//{SS}c[@r='{padded}']")
                cell.set("s", "1")
            for address in integer_cells:
                cell = script.find(f".//{SS}c[@r='{address}']")
                cell.set("s", "2")
            with_styles = padded or integer_cells
            zip_entry(result, sheet, ET.tostring(script, encoding="utf-8"))
            for item in original.namelist():
                if item == sheet:
                    continue
                content = original.read(item)
                if with_styles and item == "xl/_rels/workbook.xml.rels":
                    root = ET.fromstring(content)
                    ET.SubElement(root, PKG + "Relationship", Id="rId2",
                                  Type=REL[1:-1] + "/styles", Target="styles.xml")
                    content = ET.tostring(root, encoding="utf-8")
                if with_styles and item == "[Content_Types].xml":
                    root = ET.fromstring(content)
                    namespace = root.tag.split("}")[0] + "}"
                    ET.SubElement(root, namespace + "Override", PartName="/xl/styles.xml",
                                  ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml")
                    content = ET.tostring(root, encoding="utf-8")
                zip_entry(result, item, content)
            if with_styles:
                styles = (
                    f'<styleSheet xmlns="{SS[1:-1]}"><numFmts count="1"><numFmt numFmtId="164" formatCode="0000"/></numFmts>'
                    '<fonts count="1"><font/></fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
                    '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders>'
                    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                    '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
                    '<xf numFmtId="1" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'
                    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
                )
                zip_entry(result, "xl/styles.xml", styles)
    finally:
        source.unlink(missing_ok=True)


def fixtures(directory):
    directory.mkdir()
    write_sheet(
        directory / "合成甲.xlsx", "首批",
        [["合成数据（标题行）"], ["订单号", "含税金额", "备注"],
         ["0007", "100.50", "文字订单号"], ["0008", None, "缺金额"],
         ["F001", 0, "有缓存公式"], ["F002", 0, "无缓存公式"],
         ["CX", "19.00", "金额冲突"], [None, "2.00", "缺订单号"]],
        [("B5", "10+2.25", "12.25"), ("B6", "5*3", None)],
    )
    write_sheet(
        directory / "合成乙.xlsx", "补单",
        [["交易金额", "单据编码"], ["100.50", "0007"], ["20.00", 9],
         ["21.00", "CX"], ["5.00", "7"]],
        [], padded="B3",
    )


if __name__ == "__main__":
    fixtures(Path(sys.argv[1]))

