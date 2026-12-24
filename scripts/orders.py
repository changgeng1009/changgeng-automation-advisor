"""可独立运行的订单工作簿核对工具。版权及生成件授权见随附许可。"""
import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
from itertools import chain
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import sys
import tempfile
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

VERSION = "1.0.2"
SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAX_FILE = 24 * 1024 * 1024
MAX_EXPANDED = 100 * 1024 * 1024
MAX_ROWS = 40000
CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
GENERAL = re.compile(r"(?:[+-]?[0-9]+(?:\.[0-9]*)?|[+-]?\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
PROFILE_DEFAULTS = {
    "sheet": None, "header_row": None, "order_headers": ["订单号", "订单编号"],
    "amount_headers": ["金额", "订单金额"], "formula_policy": "reject", "allow_numeric_id": False,
    "allow_negative": False, "amount_decimals": 2, "currency": "CNY",
}
# 生成时替换此值，仍可通过 --profile 指定同格式的本地配置。
EMBEDDED_PROFILE = None


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 含重复配置项")
    return result


def direct_path(path):
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("请提供无上级跳转的明确路径")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"禁止链接、Windows 目录联接或其他重解析点：{part}")
    return path


def direct_file(path):
    path = direct_path(path)
    if not path.is_file():
        raise ValueError(f"需要可读取的普通文件：{path.name}")
    return path


def normalize(name):
    return " ".join(name.strip().split()).casefold()


def aliases(value):
    if not isinstance(value, list) or not value or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("表头别名须为非空文本列表")
    return {normalize(x) for x in value}


def validate_profile(spec):
    if not isinstance(spec, dict) or set(spec) - set(PROFILE_DEFAULTS) - {"overrides"}:
        raise ValueError("订单配置含未知字段")
    options = dict(PROFILE_DEFAULTS)
    options.update({k: v for k, v in spec.items() if k != "overrides"})
    header = options["header_row"]
    if header is not None and (type(header) is not int or not 1 <= header <= 1048576):
        raise ValueError("表头行须为有效的 Excel 行号")
    name = options["sheet"]
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("工作表名称须为非空文本")
    if aliases(options["amount_headers"]) & aliases(options["order_headers"]):
        raise ValueError("金额与订单号的别名不能重叠")
    if options["formula_policy"] not in ("reject", "cached"):
        raise ValueError("公式策略须为 reject 或 cached")
    if type(options["allow_numeric_id"]) is not bool or type(options["allow_negative"]) is not bool:
        raise ValueError("数值订单号和负金额开关需要布尔值")
    precision = options["amount_decimals"]
    if type(precision) is not int or not 0 <= precision <= 6:
        raise ValueError("金额精度须为 0–6")
    currency = options["currency"]
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("货币须用相同的三字母代码")
    overrides = spec.get("overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("逐文件配置须为对象")
    for filename, override in overrides.items():
        fields = {"sheet", "header_row", "order_headers", "amount_headers"}
        if not filename.lower().endswith(".xlsx") or any(x in filename for x in (":", "/", "\\")):
            raise ValueError("逐文件配置使用工作簿文件名")
        if not isinstance(override, dict) or set(override) - fields:
            raise ValueError("逐文件配置只允许选择工作表、表头行与别名")
        validate_profile({**options, **override})
    return {**options, "overrides": overrides}


def read_profile(path):
    path = direct_file(path)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("订单配置文件过大")
    return validate_profile(json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique))


def decimal_cell(value):
    if len(value) > 64 or not GENERAL.fullmatch(value):
        raise ValueError("金额格式不明确")
    number = Decimal(value)
    if number.copy_abs() >= Decimal("1000000000000000"):
        raise ValueError("数值超出支持范围")
    return number


def xml_part(book, name):
    data = book.read(name)
    markup = data.decode("utf-8-sig")
    if "<!DOCTYPE" in markup.upper() or "<!ENTITY" in markup.upper():
        raise ValueError("工作簿 XML 含禁用的声明")
    return ET.fromstring(markup)


def safe_book(data):
    book = ZipFile(BytesIO(data))
    try:
        members = book.infolist()
        names = [item.filename for item in members]
        if len(members) > 5000 or len(set(names)) != len(names):
            raise ValueError("工作簿部件太多或存在重名")
        if sum(item.file_size for item in members) > MAX_EXPANDED:
            raise ValueError("工作簿解压体积超过 100 MiB")
    except Exception:
        book.close()
        raise
    return book


def rich(node):
    if node is None:
        return ""
    plain = node.find(SS + "t")
    if plain is not None:
        return plain.text or ""
    return "".join(run.findtext(SS + "t", "") for run in node.findall(SS + "r"))


def styles(book):
    if "xl/styles.xml" not in book.namelist():
        return ["General"]
    root = xml_part(book, "xl/styles.xml")
    custom = {style.attrib["numFmtId"]: style.attrib["formatCode"] for style in root.findall(f"{SS}numFmts/{SS}numFmt")}
    builtin = {"0": "General", "1": "0", "2": "0.00", "3": "#,##0", "4": "#,##0.00", "49": "@"}
    return [
        custom.get(style.get("numFmtId", "0"), builtin.get(style.get("numFmtId", "0"), "未识别"))
        for style in root.findall(f"{SS}cellXfs/{SS}xf")
    ] or ["General"]


def selected_sheet(book, requested):
    index = xml_part(book, "xl/workbook.xml")
    sheets = index.findall(f"{SS}sheets/{SS}sheet")
    candidates = (
        [node for node in sheets if node.get("name") == requested] if requested else
        [node for node in sheets if node.get("state") in (None, "visible")]
    )
    if len(candidates) != 1:
        raise ValueError("无法唯一定位工作表，请在配置中指定名称")
    item = candidates[0]
    relations = xml_part(book, "xl/_rels/workbook.xml.rels")
    matches = [node for node in relations.findall(PKG + "Relationship") if node.get("Id") == item.get(REL + "id")]
    if len(matches) != 1 or matches[0].get("TargetMode") == "External":
        raise ValueError("工作表关系缺失、重复或指向外部")
    relation = matches[0]
    if not relation.get("Type", "").endswith("/worksheet"):
        raise ValueError("指定部件不是普通数据工作表")
    target = relation.attrib["Target"]
    path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
    if not path.startswith("xl/") or "\\" in path or ":" in path:
        raise ValueError("工作表路径不在工作簿内")
    return item.attrib["name"], xml_part(book, path)


def read_rows(book, options):
    name, data = selected_sheet(book, options["sheet"])
    strings = []
    if "xl/sharedStrings.xml" in book.namelist():
        strings = [rich(node) for node in xml_part(book, "xl/sharedStrings.xml").findall(SS + "si")]
    return name, sheet_rows(data, strings, styles(book))


def sheet_rows(data, strings, number_formats):
    prior = 0
    for row in data.iterfind(f"{SS}sheetData/{SS}row"):
        number = int(row.get("r") or prior + 1)
        if not prior < number <= 1048576:
            raise ValueError("工作表行号超限、重复或未按升序")
        prior = number
        cells = {}
        for node in row.findall(SS + "c"):
            address = node.attrib["r"]
            match = CELL.fullmatch(address)
            if not match or int(match[2]) != number or match[1] in cells:
                raise ValueError("单元格地址错误或重复")
            kind = node.get("t", "n")
            cache = node.findtext(SS + "v", "")
            value = cache
            if kind == "s":
                index = int(cache)
                if not 0 <= index < len(strings):
                    raise ValueError("共享字符索引超出范围")
                value = strings[index]
            elif kind == "inlineStr":
                value = rich(node.find(SS + "is"))
            formula = node.find(SS + "f")
            style = int(node.get("s", "0"))
            if not 0 <= style < len(number_formats):
                raise ValueError("样式索引超出范围")
            cells[match[1]] = (kind, value, formula, number_formats[style])
        yield number, cells


def locate_header(rows, options):
    hint = options["header_row"]
    limit = hint or 20
    prefix = []
    for row in rows:
        number, _ = row
        if number > limit:
            return header_columns(prefix, options), chain(prefix, (row,), rows)
        if hint is None or number == hint:
            prefix.append(row)
    return header_columns(prefix, options), iter(prefix)


def header_columns(rows, options):
    matches = []
    order = aliases(options["order_headers"])
    amount = aliases(options["amount_headers"])
    row_hint = options["header_row"]
    for number, cells in rows:
        if (row_hint and row_hint != number) or (row_hint is None and number > 20):
            continue
        labels = [(col, normalize(cell[1])) for col, cell in cells.items()
                  if cell[0] in ("s", "inlineStr", "str") and cell[2] is None]
        ids = [col for col, value in labels if value in order]
        totals = [col for col, value in labels if value in amount]
        if ids and totals:
            if len(ids) != 1 or len(totals) != 1:
                raise ValueError(f"第 {number} 行有多个匹配表头，请缩小别名范围")
            matches.append((number, ids[0], totals[0]))
    if len(matches) != 1:
        raise ValueError("无唯一表头，请明确表头行与别名")
    return matches[0]


BLANK = ("n", "", None, "General")
TEXT_TYPES = ("s", "inlineStr", "str")


def order_id(cell, allow_numeric):
    kind, value, formula, style = cell
    value = value.strip()
    if formula is not None:
        raise ValueError("订单号使用公式，需人工核对")
    if not value:
        raise ValueError("缺少订单号")
    if kind in TEXT_TYPES:
        if len(value) > 120:
            raise ValueError("订单号超过 120 字符")
        return value
    if kind != "n":
        raise ValueError("订单号类型不支持")
    number = decimal_cell(value)
    if number < 0 or number != number.to_integral_value():
        raise ValueError("数值订单号须为非负整数")
    digits = str(int(number))
    if re.fullmatch(r"0{2,32}", style):
        return digits.zfill(len(style))
    if allow_numeric and style in ("General", "@", "0"):
        return digits
    raise ValueError("数值订单号没有明确前导零格式")


def order_amount(cell, options):
    kind, value, formula, style = cell
    if formula is not None and options["formula_policy"] != "cached":
        raise ValueError("金额使用公式，当前策略要求人工核对")
    value = value.strip()
    if not value:
        raise ValueError("公式无缓存值" if formula is not None else "缺少金额")
    if kind not in (*TEXT_TYPES, "n") or (formula is not None and kind != "n"):
        raise ValueError("金额类型不支持")
    if kind == "n" and style not in ("General", "@") and not re.fullmatch(
        r"(?:(?:#,##)?0)(?:\.0{1,12})?", style
    ):
        raise ValueError("金额格式需人工核对，可在工作副本中转为明确数值")
    value = decimal_cell(value)
    if not options["allow_negative"] and value < 0:
        raise ValueError("负金额未获准入账")
    quantum = Decimal(1).scaleb(-options["amount_decimals"])
    rounded = value.quantize(quantum)
    if value != rounded:
        raise ValueError("金额小数精度超出配置")
    return abs(rounded) if not rounded else rounded


def formula_text(cell):
    item = cell[2]
    if item is None:
        return ""
    return item.text or f"（{item.get('t', '共享或数组')}公式引用，工作簿保留其原定义）"


def read_source(path, options, index, remaining=MAX_ROWS):
    path = direct_file(path)
    if path.suffix.lower() != ".xlsx" or path.stat().st_size > MAX_FILE:
        raise ValueError("只支持每份不超过 24 MiB 的 .xlsx")
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("工作簿超过 24 MiB")
    with safe_book(data) as book:
        sheet, rows = read_rows(book, options)
    (head, id_col, amount_col), rows = locate_header(rows, options)
    entries = []
    for number, cells in rows:
        if number <= head or not any(cell[1].strip() or cell[2] is not None for cell in cells.values()):
            continue
        if len(entries) >= remaining:
            raise ValueError(f"本批最多支持 {MAX_ROWS:,} 个数据行（表头与空白行除外）")
        ident, amount = cells.get(id_col, BLANK), cells.get(amount_col, BLANK)
        item = {
            "来源序号": index, "文件": path.name, "工作表": sheet, "行": number, "订单号单元格": f"{id_col}{number}",
            "金额单元格": f"{amount_col}{number}", "订单号原值": ident[1], "金额原值": amount[1],
            "订单号公式": formula_text(ident), "金额公式": formula_text(amount),
            "订单号": None, "金额": None, "采用公式缓存": False, "说明": [],
        }
        try:
            item["订单号"] = order_id(ident, options["allow_numeric_id"])
        except (ValueError, InvalidOperation) as exc:
            item["说明"].append(str(exc))
        try:
            item["金额"] = str(order_amount(amount, options))
            item["采用公式缓存"] = amount[2] is not None
        except (ValueError, InvalidOperation) as exc:
            item["说明"].append(str(exc))
        entries.append(item)
    return {
        "序号": index, "文件": path.name, "SHA-256": sha256(data).hexdigest(), "工作表": sheet,
        "表头行": head, "订单号列": id_col, "金额列": amount_col, "扫描数据行数": len(entries),
    }, entries


def reconcile(rows):
    groups = defaultdict(list)
    for row in rows:
        row["状态"] = "异常" if row["说明"] else "纳入"
        if row["订单号"] is not None:
            groups[row["订单号"]].append(row)
    for group in groups.values():
        if len(group) < 2:
            continue
        if any(row["说明"] for row in group) or len({row["金额"] for row in group}) != 1:
            for row in group:
                row["状态"] = "异常"
                row["说明"].append("重复订单存在无效或金额不一致的记录，整组待核对")
            continue
        reference = group[0]
        for row in group[1:]:
            row["状态"] = "重复排除"
            row["说明"].append(f"与来源 {reference['来源序号']} 的第 {reference['行']} 行金额相同，已计一次")
    included = [row for row in rows if row["状态"] == "纳入"]
    return included, [row for row in rows if row["状态"] != "纳入"]


def letters(index):
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def element(parent, tag, attrib=None):
    return ET.SubElement(parent, SS + tag, attrib or {})


def worksheet(rows):
    root = ET.Element(SS + "worksheet")
    data = element(root, "sheetData")
    for i, values in enumerate(rows, 1):
        row = element(data, "row", {"r": str(i)})
        for j, value in enumerate(values, 1):
            if value is None:
                continue
            address = f"{letters(j)}{i}"
            if isinstance(value, bool):
                cell = element(row, "c", {"r": address, "t": "b"})
                element(cell, "v").text = "1" if value else "0"
                continue
            if isinstance(value, int):
                cell = element(row, "c", {"r": address})
                element(cell, "v").text = str(value)
                continue
            cell = element(row, "c", {"r": address, "t": "inlineStr"})
            item = element(element(cell, "is"), "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
            item.text = str(value)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def zip_entry(book, name, data):
    book.writestr(ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data, compress_type=ZIP_DEFLATED)


def create_xlsx(path, sheets):
    content = "http://schemas.openxmlformats.org/package/2006/content-types"
    workbook_rel = REL[1:-1]
    types = ET.Element(f"{{{content}}}Types")
    for ext, mime in (("rels", "application/vnd.openxmlformats-package.relationships+xml"), ("xml", "application/xml")):
        ET.SubElement(types, f"{{{content}}}Default", Extension=ext, ContentType=mime)
    rels = ET.Element(PKG + "Relationships")
    ET.SubElement(rels, PKG + "Relationship", Id="rId1", Type=f"{workbook_rel}/officeDocument", Target="xl/workbook.xml")
    book = ET.Element(SS + "workbook")
    work_sheets = element(book, "sheets")
    sheet_rels = ET.Element(PKG + "Relationships")
    objects = {"_rels/.rels": rels, "xl/workbook.xml": book, "xl/_rels/workbook.xml.rels": sheet_rels}
    targets = [("xl/workbook.xml", "spreadsheetml.sheet.main")]
    with ZipFile(path, "x") as archive:
        for i, (name, rows) in enumerate(sheets.items(), 1):
            tag = f"rId{i}"
            target = f"worksheets/sheet{i}.xml"
            element(work_sheets, "sheet", {"name": name, "sheetId": str(i), REL + "id": tag})
            ET.SubElement(sheet_rels, PKG + "Relationship", Id=tag, Type=f"{workbook_rel}/worksheet", Target=target)
            targets.append((f"xl/{target}", "spreadsheetml.worksheet"))
            zip_entry(archive, f"xl/{target}", worksheet(rows))
        for target, mime in targets:
            ET.SubElement(types, f"{{{content}}}Override", PartName=f"/{target}",
                          ContentType=f"application/vnd.openxmlformats-officedocument.{mime}+xml")
        objects["[Content_Types].xml"] = types
        for location, root in objects.items():
            zip_entry(archive, location, ET.tostring(root, encoding="utf-8", xml_declaration=True))


def table(rows, names):
    return [names] + [[("；".join(row[key]) if isinstance(row[key], list) else row[key]) for key in names] for row in rows]


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"


def publish(out, signature, summary, sheets, entries):
    destination = direct_path(out)
    products = ("订单核对.xlsx", "逐行证据.json")
    if destination.exists():
        if not destination.is_dir():
            raise ValueError("输出位置须为目录")
        receipt_path = direct_file(destination / "运行回执.json")
        artifacts = {name: direct_file(destination / name) for name in products}
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        matching = (
            receipt.get("运行签名") == signature and receipt.get("汇总") == summary
            and set(receipt.get("产物", {})) == set(products)
            and all(sha256(artifacts[name].read_bytes()).hexdigest() == expected
                    for name, expected in receipt["产物"].items())
        )
        if not matching:
            raise ValueError("输出已存在且与本次输入或产物摘要不一致，请选新目录")
        return {**receipt, "状态": "同批次复跑，沿用经复核的产物"}
    lock = direct_path(destination.with_name(f".{destination.name}.write"))
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("输出目录正在写入或有中断锁，请核查后使用新目录") from exc
    staging = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=".订单暂存-", dir=destination.parent))
        create_xlsx(staging / "订单核对.xlsx", sheets)
        (staging / "逐行证据.json").write_bytes(dump(entries))
        files = {path.name: sha256(path.read_bytes()).hexdigest() for path in staging.iterdir()}
        receipt = {"版本": VERSION, "运行签名": signature, "汇总": summary, "产物": files}
        (staging / "运行回执.json").write_bytes(dump(receipt))
        if direct_path(destination).exists():
            raise ValueError("输出目录已由其他进程创建，未覆盖")
        staging.rename(destination)
        return {**receipt, "状态": "已从工作副本生成结果"}
    finally:
        if staging is not None and staging.exists():
            for name in (*products, "运行回执.json"):
                (direct_path(staging) / name).unlink(missing_ok=True)
            staging.rmdir()
        lock.rmdir()


def run(inputs, options, out, work_root=None):
    actual = [direct_path(path) for path in inputs]
    out = direct_path(out)
    if work_root is not None:
        root = direct_path(work_root)
        if not root.is_dir():
            raise ValueError("授权工作区须为现有目录")
        if any(path == root or not path.is_relative_to(root) for path in (*actual, out)):
            raise ValueError("输入副本和输出须位于已指定的授权工作区内")
    if not 1 <= len(actual) <= 16 or len(set(actual)) != len(actual):
        raise ValueError("每批允许 1–16 份不同的工作簿副本")
    file_names = [path.name for path in actual]
    if len({name.casefold() for name in file_names}) != len(file_names):
        raise ValueError("源文件名须可唯一追溯，请为工作副本使用不同文件名")
    if set(options["overrides"]) - set(file_names):
        raise ValueError("配置包含未提供的工作簿文件名，请核对逐文件设置")
    sources, rows = [], []
    for i, path in enumerate(actual, 1):
        try:
            src, items = read_source(path, {**options, **options["overrides"].get(path.name, {})}, i, MAX_ROWS - len(rows))
        except (ValueError, OSError, KeyError, IndexError, ET.ParseError, BadZipFile) as exc:
            raise ValueError(f"{path.name}：{exc}") from exc
        sources.append(src)
        rows.extend(items)
    kept, issues = reconcile(rows)
    quantum = Decimal(1).scaleb(-options["amount_decimals"])
    total = sum((Decimal(row["金额"]) for row in kept), Decimal(0)).quantize(quantum)
    summary = {
        "货币": options["currency"], "总额": str(total), "数据行": len(rows), "纳入行": len(kept),
        "异常行": len(issues), "待人工核对行": sum(row["状态"] == "异常" for row in issues),
        "重复排除行": sum(row["状态"] == "重复排除" for row in issues),
        "纳入的缓存公式行": sum(row["采用公式缓存"] for row in kept), "公式策略": options["formula_policy"],
    }
    if summary["纳入的缓存公式行"]:
        summary["公式说明"] = "采用文件已有缓存，未计算公式或验证缓存时效"
    key = {"版本": VERSION, "来源": sources, "配置": options}
    signature = sha256(dump(key)).hexdigest()
    cols = ["来源序号", "文件", "工作表", "行", "订单号单元格", "金额单元格", "订单号原值", "金额原值",
            "订单号公式", "金额公式", "订单号", "金额", "采用公式缓存", "状态", "说明"]
    sheets = {
        "汇总": [["项目", "结果"]] + [[label, value] for label, value in summary.items()],
        "纳入明细": table(kept, cols), "异常明细": table(issues, cols),
        "来源工作簿": table(sources, ["序号", "文件", "SHA-256", "工作表", "表头行", "订单号列", "金额列", "扫描数据行数"]),
    }
    return publish(out, signature, summary, sheets, {**key, "汇总": summary, "明细": rows})


def main():
    cli = argparse.ArgumentParser(description="核对 .xlsx 工作副本。输入为副本，使用新输出目录。")
    cli.add_argument("--profile", type=Path, help="订单配置 JSON；生成件可用内置配置")
    cli.add_argument("--out", type=Path, required=True, help="结果目录；其父目录须存在")
    cli.add_argument("--work-root", type=Path, help="指定后，输入副本和输出均须在此目录内")
    cli.add_argument("inputs", type=Path, nargs="+", help="工作簿副本路径")
    args = cli.parse_args()
    if args.profile is None and EMBEDDED_PROFILE is None:
        cli.error("须提供 --profile")
    options = read_profile(args.profile) if args.profile else validate_profile(EMBEDDED_PROFILE)
    result = run(args.inputs, options, args.out, args.work_root)
    sys.stdout.write(dump(result).decode("utf-8"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, ET.ParseError, KeyboardInterrupt) as exc:
        sys.stderr.write(f"订单核对未完成：{exc or '执行被中断'}\n")
        sys.exit(2)

