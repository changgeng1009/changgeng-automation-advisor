"""从当前技能目录自测。所有证据写入调用方指定的新目录。"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
EXAMPLES = SKILL / "examples"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(EXAMPLES))
from archive import VERSION, encoded, wrapped
from make_orders_fixture import write_sheet
from orders import SS, create_xlsx


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, value):
    path.write_bytes(encoded(value, pretty=True))
    return path


def checksum(path):
    return sha256(path.read_bytes()).hexdigest()


class Runner:
    def __init__(self, out):
        self.out = out
        self.log = []
        self.tests = []

    def call(self, executable, *args, okay=True, cwd=None):
        command = [sys.executable, "-B", str(executable), *map(str, args)]
        result = subprocess.run(command, cwd=cwd or self.out, capture_output=True, encoding="utf-8", timeout=45)
        self.log.append({"命令": command, "返回码": result.returncode, "标准输出": result.stdout, "标准错误": result.stderr})
        assert (result.returncode == 0) == okay, result.stderr or result.stdout
        return json.loads(result.stdout) if result.stdout.startswith("{") else result.stderr

    def client(self, *args, **kwargs):
        return self.call(SCRIPTS / "advisor.py", *args, **kwargs)

    def check(self, name, test):
        try:
            evidence = test(self)
        except Exception as exc:
            self.tests.append({"项目": name, "状态": "失败", "原因": repr(exc)})
            write(self.out / "开发自测.json", {"用例": self.tests, "命令": self.log})
            raise
        self.tests.append({"项目": name, "状态": "通过", "证据": evidence})


def test_calculation(run):
    source = EXAMPLES / "调查与测算.json"
    report = run.client("analyze", source)
    orders, approval = report["机会清单"]
    net = Decimal(120) * (15 - 5 - Decimal("0.1") * 20) / 60 - 2
    assert net == 14
    assert Decimal(orders["工时"]["每月净节省小时"]) == net
    assert orders["工时"]["工时平衡期"]["月"] == "0.4286"
    assert orders["工时"]["性质"] == "预期口径"
    assert orders["机会价值"]["每月工时机会价值"] == "840"
    assert orders["现金"]["每月净现金节省"] == "-50"
    assert orders["现金"]["现金回本期"]["月"] is None
    assert orders["阶段"] == "隔离试点"
    assert len(orders["技术比较"]) == 6
    assert approval["处理建议"] == "保留人工" and approval["工时"]["性质"] == "待补数据"
    assert "exception_minutes" in approval["采集办法"]
    variants = read(source)
    variants["steps"][0]["measurement"]["automated_minutes"]["value"] = 60
    variants["steps"][0]["measurement"]["cash_saved_month"]["value"] = 85
    variants["steps"][0]["measurement"].pop("cash_setup")
    path = write(run.out / "缺项及负工时.json", variants)
    varied = run.client("analyze", path)["机会清单"][0]
    assert varied["工时"]["每月净节省小时"] == "-96"
    assert varied["工时"]["工时平衡期"]["月"] is None
    assert varied["现金"]["每月净现金节省"] == "35"
    assert varied["现金"]["现金回本期"]["月"] is None
    assert "cash_setup" in varied["现金"]["现金回本期"]["待补"]
    variants["steps"][0]["measurement"]["cash_setup"] = {"value": 105, "kind": "实测", "source": "新合成采购单"}
    write(path, variants)
    revised = run.client("analyze", path)["机会清单"][0]
    assert revised["现金"]["现金回本期"]["月"] == "3"
    variants["steps"][0]["measurement"]["exception_rate"]["value"] = "1.1"
    write(path, variants)
    assert "异常比例" in run.client("analyze", path, okay=False)
    return {"原样例": orders["工时"], "负工时样例": varied["工时"], "正现金样例": revised["现金"]}


def test_partial_costs(run):
    raw = read(EXAMPLES / "调查与测算.json")
    measurement = raw["steps"][0]["measurement"]
    for key in ("cash_setup", "setup_hours", "training_hours"):
        measurement.pop(key)
    measurement["cash_saved_month"]["value"] = 85
    file = write(run.out / "缺一次性投入.json", raw)
    result = run.client("analyze", file)["机会清单"][0]
    assert result["工时"]["每月净节省小时"] == "14"
    assert result["机会价值"]["每月工时机会价值"] == "840"
    assert result["现金"]["每月净现金节省"] == "35"
    assert set(result["工时"]["工时平衡期"]["待补"]) == {"setup_hours", "training_hours"}
    assert set(result["现金"]["现金回本期"]["待补"]) == {"cash_setup"}
    assert result["工时"]["工时平衡期"]["月"] is None and result["现金"]["现金回本期"]["月"] is None
    measurement["cash_saved_month"]["value"] = 0
    write(file, raw)
    negative = run.client("analyze", file)["机会清单"][0]["现金"]
    assert negative["每月净现金节省"] == "-50" and negative["现金回本期"]["状态"] == "无有限回本期"
    return {"缺一次性投入时": result, "月度现金为负时": negative}


def test_pilot(run):
    source = EXAMPLES / "试点复盘.json"
    result = run.client("pilot", source)
    assert result["实测合计"] == {"基准分钟": "75", "试点分钟": "35", "错误数": "0", "节省百分比": "53.3333"}
    assert result["判断"] == "指标通过，等待推广批准"
    assert len(result["预期"]) == 1
    data = read(source)
    data["samples"][0]["errors"] = 1
    example = write(run.out / "复盘变体.json", data)
    assert run.client("pilot", example)["判断"] == "未通过，修正并重测"
    data["samples"] = [row for row in data["samples"] if row["kind"] == "预期"]
    write(example, data)
    assert run.client("pilot", example)["判断"] == "仅有预期，等待实测试点"
    return result["实测合计"]


def test_approval_history(run):
    original = read(EXAMPLES / "试点复盘.json")
    today = date.today()
    approved = {
        "status": "已批准", "scope": {"action": "推广", "step_id": "orders", "boundary": "仅合成门店甲，四个受控批次"},
        "source": "合成审批单 P-02", "reviewer": "合成责任人甲",
        "decided_on": (today - timedelta(days=4)).isoformat(),
        "valid_until": (today + timedelta(days=4)).isoformat(),
    }
    cases = {
        "拒绝文本": ("审批拒绝", "已拒绝"),
        "待审文本": ("尚在审核", "待核对"),
        "旧版肯定文本": ("主管曾说已批准", "待核对"),
        "正式拒绝": ({"status": "已拒绝", "source": "合成审批单 P-01"}, "已拒绝"),
        "撤销": ({"status": "已撤销", "source": "合成撤销单 P-03"}, "已撤销"),
        "明确同范围": (approved, "已批准"),
        "其他步骤": ({**approved, "scope": {**approved["scope"], "step_id": "other"}}, "待核对"),
        "只批准试验": ({**approved, "scope": {**approved["scope"], "action": "隔离试点"}}, "待核对"),
        "无范围凭证": ({**approved, "scope": {}}, "待核对"),
        "无责任人": ({**approved, "reviewer": ""}, "待核对"),
        "到期审批": ({**approved, "valid_until": (today - timedelta(days=1)).isoformat()}, "已过期"),
        "未来生效": ({**approved, "decided_on": (today + timedelta(days=1)).isoformat()}, "待核对"),
    }
    evidence = {}
    folder = run.out / "审批变体"
    folder.mkdir()
    for name, (approval, status) in cases.items():
        file = write(folder / f"{name}.json", {**original, "approval": approval})
        result = run.client("pilot", file)
        assert result["指标判断"] == "指标通过" and result["推广审批"]["状态"] == status
        assert ("限范围批准" in result["判断"]) == (status == "已批准")
        evidence[name] = result["判断"]
    root = folder / "档案"
    local = ("--root", root, "--project", "approval-check")
    run.client(*local, "init")
    run.client(*local, "put", "pilot", "trial", folder / "拒绝文本.json", "--expect", 1)
    envelope = read(root / "项目档案.json")
    envelope["version"] = "1.0.0"
    legacy = write(folder / "旧发行版备份.json", envelope)
    migration = ("--root", folder / "旧版迁入", "--project", "approval-check")
    migrated = run.client(*migration, "restore", legacy, "--apply")
    assert (migrated["来源发行版"], migrated["目标发行版"]) == ("1.0.0", VERSION)
    assert run.client(*migration, "show", "trial")["复算"]["推广审批"]["状态"] == "已拒绝"
    run.client(*local, "put", "pilot", "trial", folder / "明确同范围.json", "--expect", 2)
    run.client(*local, "put", "pilot", "trial", folder / "撤销.json", "--expect", 3)
    export = folder / "含审批历史备份.json"
    run.client(*local, "backup", export, "--apply")
    main = ("--root", folder / "接收端", "--project", "approval-check")
    restored = run.client(*main, "restore", export, "--apply")
    assert "实际操作授权不迁移" in restored["外部文件及授权"]
    current = run.client(*main, "show", "trial")["复算"]
    assert current["推广审批"]["状态"] == "已撤销" and "限范围批准" not in current["判断"]
    item_changes = [
        entry["items"]["trial"]["payload"]["approval"] for entry in read(export)["data"]["history"]
        if "trial" in entry["items"]
    ]
    assert item_changes == ["审批拒绝", approved, {"status": "已撤销", "source": "合成撤销单 P-03"}]
    assert not list((folder / "接收端").glob("*.xlsx"))
    return {"审批样例": evidence, "来源版本": migrated["来源发行版"], "审批历史": len(item_changes),
            "迁入结论": current["判断"], "迁移范围": restored["迁移范围"]}


def test_plan(run):
    source = EXAMPLES / "ERP实施方案.json"
    plan = run.client("integration", source)
    assert len(plan["试点步骤"]) == 3
    assert "订单" in plan["数据映射和对照口径"][0]
    assert "只读" in plan["最小权限及审批"][0]
    assert "停手" in plan["回退"]["触发条件"]
    output = run.out / "集成方案.md"
    run.client("integration", source, "--format", "md", "--out", output)
    assert "验收清单" in output.read_text(encoding="utf-8")
    before = checksum(output)
    run.client("integration", source, "--format", "md", "--out", output, okay=False)
    assert checksum(output) == before
    return plan


def test_cap(run):
    okay = run.client("--root", run.out, "capabilities", "--probe-write")
    assert "已写入" in okay["L2"]["写入"]
    assert "已运行" in okay["L3"]["本地计算"]
    obstacle = run.out / "普通文件.txt"
    obstacle.write_text("测试占位", encoding="utf-8")
    blocked = run.client("--root", obstacle, "capabilities", "--probe-write")
    assert "受阻" in blocked["L2"]["写入"]
    assert "已运行" in blocked["L3"]["本地计算"]
    recovery = run.client("--root", run.out, "capabilities", "--probe-write")
    assert recovery == okay and not list(run.out.glob(".advisor-probe-*"))
    return {"正常": okay, "写入目标非目录": blocked, "恢复": recovery}


def test_state(run):
    root = run.out / "甲项目"
    local = ("--root", root, "--project", "project-a")
    run.client(*local, "init")
    status = run.client(*local, "status")
    assert status["修订"] == 1 and status["模式"] == "极简"
    run.client(*local, "put", "survey", "sample", EXAMPLES / "调查与测算.json", "--expect", 1)
    assert run.client(*local, "put", "survey", "sample", EXAMPLES / "调查与测算.json", "--expect", 1)["状态"] == "无变更"
    assert run.client(*local, "mode", "引导", "--expect", 2)["当前修订"] == 3
    assert run.client(*local, "mode", "高级", "--expect", 3)["当前修订"] == 4
    assert run.client(*local, "configure", "--formula-policy", "cached", "--expect", 4)["当前修订"] == 5
    run.client(*local, "put", "pilot", "trial", EXAMPLES / "试点复盘.json", "--expect", 5)
    state = root / "项目档案.json"
    old = checksum(state)
    assert run.client(*local, "rollback", 4)["待恢复规则"]["formula_policy"] == {"当前": "cached", "恢复后": "reject"}
    assert checksum(state) == old
    assert "修订" in run.client(*local, "rollback", 4, "--apply", "--expect", 5, okay=False)
    assert checksum(state) == old
    run.client(*local, "rollback", 4, "--apply", "--expect", 6)
    status = run.client(*local, "resume")
    assert status["模式"] == "高级" and status["规则"]["formula_policy"] == "reject"
    assert status["资料"] == {"sample": "survey", "trial": "pilot"} and status["修订"] == 7
    assert run.client(*local, "show", "trial")["复算"]["判断"] == "指标通过，等待推广批准"
    assert not status["维护"]["发现"]
    neighbor = ("--root", run.out / "乙项目", "--project", "project-b")
    run.client(*neighbor, "init")
    assert "没有该资料" in run.client(*neighbor, "show", "sample", okay=False)
    assert "标识" in run.client("--root", root, "--project", "project-b", "status", okay=False)
    return status


def test_maintenance(run):
    root = run.out / "甲项目"
    local = ("--root", root, "--project", "project-a")
    fake = root / "证据.txt"
    fake.write_text("合成产物", encoding="utf-8")
    tool = write(run.out / "工具记录.json", {"title": "合成试点工具", "version": "1.0",
                 "files": {"证据.txt": checksum(fake)}, "next": "复核异常"})
    run.client(*local, "put", "tool", "tool", tool, "--expect", 7)
    run.client(*local, "put", "survey", "duplicate", EXAMPLES / "调查与测算.json", "--expect", 8)
    other = read(EXAMPLES / "调查与测算.json")
    other["steps"][0]["risk"] = "中"
    file = write(run.out / "流程冲突.json", other)
    run.client(*local, "put", "survey", "changed", file, "--expect", 9)
    fake.write_text("合成修改", encoding="utf-8")
    archived = read(root / "项目档案.json")["data"]
    archived["items"]["tool"]["saved"] = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    archived["history"][-1]["items"]["tool"]["saved"] = archived["items"]["tool"]["saved"]
    aged = write(run.out / "预置老化备份.json", wrapped(archived))
    aged_root = run.out / "维护隔离目录"
    aged_local = ("--root", aged_root, "--project", "project-a")
    run.client(*aged_local, "restore", aged, "--apply")
    shutil.copy2(fake, aged_root / fake.name)
    result = run.client(*aged_local, "maintain")
    assert {item["问题"] for item in result["发现"]} == {
        "同编号步骤的定义冲突", "相同资料已另存", "工具证据缺失、变化或不可读", "超过复查间隔",
    }
    assert result["当前修订"] == 10
    return result


def test_backup_and_interruption(run):
    root = run.out / "甲项目"
    local = ("--root", root, "--project", "project-a")
    state = root / "项目档案.json"
    before = checksum(state)
    destination = run.out / "迁移.json"
    assert run.client(*local, "backup", destination)["状态"] == "预览" and not destination.exists()
    run.client(*local, "backup", destination, "--apply")
    replica = run.out / "试恢复"
    restored = ("--root", replica, "--project", "project-a")
    assert run.client(*restored, "restore", destination)["状态"] == "预览" and not replica.exists()
    run.client(*restored, "restore", destination, "--apply")
    duplicate = replica / "项目档案.json"
    assert checksum(duplicate) == before
    run.client(*restored, "restore", destination, "--apply", okay=False)
    assert checksum(duplicate) == before
    damaged_content = read(destination)
    damaged_content["data"]["mode"] = "极简"
    damaged = write(run.out / "损坏备份.json", damaged_content)
    bad_target = run.out / "损坏恢复"
    run.client("--root", bad_target, "--project", "project-a", "restore", damaged, "--apply", okay=False)
    assert not bad_target.exists()
    lock = root / ".advisor-write"
    lock.mkdir()
    assert "写入锁" in run.client(*local, "mode", "极简", "--expect", 10, okay=False)
    assert checksum(state) == before
    lock.rmdir()
    assert run.client(*local, "mode", "极简", "--expect", 10)["当前修订"] == 11
    assert run.client(*local, "mode", "极简", "--expect", 10)["状态"] == "无变更"
    assert run.client(*local, "purge", "sample")["当前存在"]
    run.client(*local, "purge", "sample", "--apply", "--expect", 11)
    new = read(state)["data"]
    assert "sample" not in new["items"] and all("sample" not in event["items"] for event in new["history"])
    assert "trial" in new["items"] and checksum(duplicate) == before
    return {"迁移摘要": before, "受阻恢复": "无目标文件", "恢复后修订": new["revision"], "新资料保留": list(new["items"])}


def test_secrets(run):
    root = run.out / "甲项目"
    local = ("--root", root, "--project", "project-a")
    state = root / "项目档案.json"
    before = checksum(state)
    variants = (
        "Authorization: Bearer SYNTHETIC_ORDERS_TEST",
        "postgres://sample:fixture-password@example.invalid/erp",
        "OPENAI_API_KEY=synthetic-keys-only-for-test",
        "密码：合成测试标记",
        "github_pat_SYNTHETICMARKERONLY0000000",
        "refresh_token=synthetic_token_only",
    )
    survey = read(EXAMPLES / "调查与测算.json")
    for i, marker in enumerate(variants):
        source = deepcopy(survey)
        source["steps"][0]["evidence"] = marker
        path = write(run.out / f"假凭据{i}.json", source)
        error = run.client(*local, "put", "survey", "secret", path, "--expect", 12, okay=False)
        assert "凭据" in error and marker not in error
        assert checksum(state) == before
    snapshot = read(state)["data"]
    snapshot["items"]["trial"]["payload"]["plan"]["baseline"] = variants[1]
    snapshot["history"][-1]["items"]["trial"]["payload"]["plan"]["baseline"] = variants[1]
    forged = write(run.out / "含假凭据备份.json", wrapped(snapshot))
    rejected = run.out / "假凭据迁移拒绝"
    assert "凭据" in run.client("--root", rejected, "--project", "project-a", "restore", forged, "--apply", okay=False)
    assert not rejected.exists()
    profile = read(EXAMPLES / "订单配置.json")
    profile["order_headers"].append(variants[0])
    path = write(run.out / "含假凭据配置.json", profile)
    rejected_tool = run.out / "违规工具.py"
    assert "凭据" in run.call(SCRIPTS / "make_order_tool.py", "--profile", path, "--out", rejected_tool, okay=False)
    assert not rejected_tool.exists()
    # 手工篡改的项目档案即便摘要正确，也不能通过正式备份入口转移。
    poisoned_parent = run.out / "手工污染档案"
    poisoned_parent.mkdir()
    shutil.copy2(forged, poisoned_parent / "项目档案.json")
    rejected_archive = run.out / "不应出现的备份.json"
    assert "凭据" in run.client("--root", poisoned_parent, "--project", "project-a", "backup", rejected_archive, "--apply", okay=False)
    assert not rejected_archive.exists()
    return {"拦截写档和备份恢复": len(variants), "备份拒绝": True, "生成件拒绝": True, "原状态": before}


def test_order_workbooks(run):
    originals = run.out / "订单原件"
    run.call(EXAMPLES / "make_orders_fixture.py", originals)
    copies = run.out / "订单副本"
    shutil.copytree(originals, copies)
    paths = sorted(copies.glob("*.xlsx"))
    before = {str(path): checksum(path) for path in (*originals.glob("*.xlsx"), *paths)}
    generated = run.out / "独立运行"
    generated.mkdir()
    tool = generated / "本地对账工具.py"
    standard = EXAMPLES / "订单配置.json"
    receipt = run.call(SCRIPTS / "make_order_tool.py", "--profile", standard, "--out", tool)
    assert receipt["SHA-256"] == checksum(tool)
    assert "版权" in tool.read_text(encoding="utf-8")
    assert len(list(generated.iterdir())) == 1
    destination = run.out / "订单结果"
    result = run.call(tool, "--out", destination, *paths, cwd=generated)
    rows = read(destination / "逐行证据.json")
    assert rows["汇总"]["总额"] == "125.50" and rows["汇总"]["异常行"] == 7
    chosen = {row["订单号"]: row["金额"] for row in rows["明细"] if row["状态"] == "纳入"}
    assert chosen == {"0007": "100.50", "0009": "20.00", "7": "5.00"}
    independently = sum((Decimal(value) for value in chosen.values()), Decimal("0"))
    assert str(independently) == "125.50"
    assert sum(row["订单号"] == "CX" and row["状态"] == "异常" for row in rows["明细"]) == 2
    assert all(record["SHA-256"] == before[str(path)] for record, path in zip(rows["来源"], paths))
    with ZipFile(destination / "订单核对.xlsx") as workbook:
        assert workbook.testzip() is None
        root = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        assert "125.50" in [node.text for node in root.findall(f".//{SS}t")]
        details = ET.fromstring(workbook.read("xl/worksheets/sheet3.xml"))
        assert "10+2.25" in [node.text for node in details.findall(f".//{SS}t")] and details.find(f".//{SS}f") is None
        for index in (2, 3):
            sheet = ET.fromstring(workbook.read(f"xl/worksheets/sheet{index}.xml"))
            cell = sheet.find(f".//{SS}c[@r='M2']")
            assert cell.get("t") == "b" and cell.findtext(SS + "v") == "0"
    snapshot = {file.name: checksum(file) for file in destination.iterdir()}
    repeat = run.call(tool, "--out", destination, *paths, cwd=generated)
    assert repeat["运行签名"] == result["运行签名"]
    assert repeat["状态"].startswith("同批次复跑")
    assert {file.name: checksum(file) for file in destination.iterdir()} == snapshot
    variants = read(standard)
    variants["formula_policy"] = "cached"
    config = write(run.out / "缓存公式策略.json", variants)
    cached = run.call(tool, "--profile", config, "--out", run.out / "缓存结果", *paths, cwd=generated)
    assert cached["汇总"]["总额"] == "137.75" and cached["汇总"]["纳入的缓存公式行"] == 1
    assert cached["汇总"]["异常行"] == 6
    with ZipFile(run.out / "缓存结果" / "订单核对.xlsx") as workbook:
        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet2.xml"))
        flags = [cell.findtext(SS + "v") for cell in sheet.iter(SS + "c") if cell.get("t") == "b"]
        assert flags.count("1") == 1 and flags.count("0") == 3
    assert "不一致" in run.call(tool, "--profile", config, "--out", destination, *paths, okay=False)
    outcome = destination / "订单核对.xlsx"
    outcome.write_bytes(outcome.read_bytes() + b"synthetic-tamper")
    assert "不一致" in run.call(tool, "--out", destination, *paths, okay=False)
    recovery = run.call(tool, "--out", run.out / "拨正结果", *paths)
    assert recovery["汇总"]["总额"] == "125.50"
    assert before == {str(path): checksum(path) for path in (*originals.glob("*.xlsx"), *paths)}
    return {"默认": result, "缓存": cached, "输入不变": before, "复跑产物原摘要": snapshot}


def test_new_workbooks(run):
    folder = run.out / "替换工作簿"
    folder.mkdir()
    paths = (folder / "一.xlsx", folder / "二.xlsx")
    create_xlsx(paths[0], {"局部测试": [["流水标识", "应收"], ["000X", "99"], ["F02", "=9+8"], ["Z12", "-9.33"]]})
    create_xlsx(paths[1], {"复核数据": [["封面"], ["实收", "唯一业务键"], ["22.20", "000X"], ["80", "Z13"]]})
    profile = write(folder / "本地配置.json", {
        "order_headers": ["流水标识"], "amount_headers": ["应收"], "allow_negative": True,
        "overrides": {"二.xlsx": {"sheet": "复核数据", "header_row": 2, "order_headers": ["唯一业务键"], "amount_headers": ["实收"]}},
    })
    output = folder / "结果"
    receipt = run.call(SCRIPTS / "orders.py", "--profile", profile, "--out", output, *paths)
    assert receipt["汇总"]["总额"] == "70.67"
    assert receipt["汇总"]["异常行"] == 3 and receipt["汇总"]["纳入行"] == 2
    invalid = write(folder / "错误映射.json", {"order_headers": ["重复列名"], "amount_headers": ["金额"]})
    rejected = folder / "错误映射结果"
    assert "表头" in run.call(SCRIPTS / "orders.py", "--profile", invalid, "--out", rejected, *paths, okay=False)
    assert not rejected.exists()
    return receipt


def test_numeric_ids(run):
    folder = run.out / "数字订单号"
    folder.mkdir()
    sources = (folder / "格式.xlsx", folder / "文本.xlsx")
    write_sheet(
        sources[0], "格式表", [["订单号", "金额"], [7, "12"], [9, "20"], [8, "40"]],
        [], padded="A3", integer_cells=("A2",),
    )
    create_xlsx(sources[1], {"文本表": [["订单号", "金额"], ["7", "50"], ["0007", "30"], ["0009", "20"]]})
    before = [checksum(path) for path in sources]
    profile = write(folder / "配置.json", {})
    binary = folder / "离包核对.py"
    run.call(SCRIPTS / "make_order_tool.py", "--profile", profile, "--out", binary)
    conservative = folder / "默认结果"
    result = run.call(binary, "--work-root", folder, "--out", conservative, *sources)
    assert result["汇总"]["总额"] == "100.00"
    rows = read(conservative / "逐行证据.json")["明细"]
    assert {row["订单号"] for row in rows if row["状态"] == "纳入"} == {"7", "0007", "0009"}
    assert all(row["订单号"] is None and row["状态"] == "异常" for row in (rows[0], rows[2]))
    explicit = write(folder / "允许普通整数.json", {"allow_numeric_id": True})
    destination = folder / "显式允许"
    opt_in = run.call(binary, "--profile", explicit, "--out", destination, *sources)
    assert opt_in["汇总"]["总额"] == "90.00"
    rows = read(destination / "逐行证据.json")["明细"]
    assert all(row["状态"] == "异常" and "整组待核对" in row["说明"][0] for row in (rows[0], rows[3]))
    assert rows[2]["订单号"] == "8" and rows[2]["状态"] == "纳入"
    assert [checksum(path) for path in sources] == before
    return {"默认": result, "显式允许": opt_in, "输入摘要": before}


def test_order_paths(run):
    folder = run.out / "路径边界"
    folder.mkdir()
    work = folder / "许可工作区"
    work.mkdir()
    other = folder / "独立测试目录"
    other.mkdir()
    source = work / "副本.xlsx"
    other_source = other / "副本.xlsx"
    create_xlsx(source, {"数据表": [["订单号", "金额"], ["0013", "15.00"]]})
    shutil.copy2(source, other_source)
    profile = write(work / "配置.json", {})
    tool = work / "生成核对工具.py"
    run.call(SCRIPTS / "make_order_tool.py", "--profile", profile, "--out", tool)
    result = work / "结果"
    direct = run.call(tool, "--work-root", work, "--out", result, source)
    assert direct["汇总"]["总额"] == "15.00"
    assert "授权工作区" in run.call(tool, "--work-root", work, "--out", work / "拒绝读", other_source, okay=False)
    assert "授权工作区" in run.call(tool, "--work-root", work, "--out", other / "拒绝写", source, okay=False)
    assert not (other / "拒绝写").exists() and not (work / "拒绝读").exists()
    alias = work / "目录入口"
    if os.name == "nt":
        windows_shell = shutil.which("pwsh")
        if not windows_shell:
            return {"工作区边界": "已验证", "目录联接": "未执行，测试环境缺 PowerShell 7"}
        command = [windows_shell, "-NoProfile", "-NonInteractive", "-Command",
                   "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:AO_TEST_LINK -Target $env:AO_TEST_TARGET | Out-Null"]
        bridge = subprocess.run(
            command,
            env={**os.environ, "AO_TEST_LINK": str(alias), "AO_TEST_TARGET": str(other)},
            capture_output=True, timeout=30,
        )
        run.log.append({"命令": command, "返回码": bridge.returncode, "联接位置": str(alias), "联接目标": str(other)})
        assert bridge.returncode == 0, bridge.stderr
        kind = "Windows 目录联接"
    else:
        alias.symlink_to(other, target_is_directory=True)
        kind = "目录符号链接"
    try:
        assert "重解析点" in run.call(tool, "--out", work / "跳转读取", alias / "副本.xlsx", okay=False)
        assert "重解析点" in run.call(tool, "--out", alias / "跳转写入", source, okay=False)
        assert "重解析点" in run.call(tool, "--out", alias, source, okay=False)
        shutil.copytree(result, other / "结果")
        assert "重解析点" in run.call(tool, "--out", alias / "结果", source, okay=False)
        assert not (other / "跳转写入").exists() and not (work / "跳转读取").exists()
        assert checksum(source) == checksum(other_source)
    finally:
        alias.rmdir() if os.name == "nt" else alias.unlink()
    next_run = run.call(tool, "--work-root", work, "--out", result, source)
    assert next_run["状态"].startswith("同批次复跑")
    return {"输入范围": "已验证", "跳转类型": kind, "路径": "读取输入、创建输出、输出本身及重跑均拦截",
            "普通目录重跑": next_run["状态"]}


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir()
    run = Runner(out)
    for case, label in (
        (test_calculation, "调查、选型与独立复算"),
        (test_partial_costs, "保留已知月度净值与缺一次性投入的回本状态"),
        (test_pilot, "预期和实测、试点失败及审批边界"),
        (test_approval_history, "推广范围、拒绝撤销、有效期及历史迁移"),
        (test_plan, "复杂集成方案和输出保护"),
        (test_cap, "能力探针与写入受阻后的恢复"),
        (test_state, "项目隔离、三种模式、幂等更新与规则回退"),
        (test_maintenance, "重复、冲突、过时与引用故障"),
        (test_backup_and_interruption, "备份校验、空目录恢复、锁中断与删除"),
        (test_secrets, "常见显式凭据保护"),
        (test_order_workbooks, "独立生成件、两个输入副本、公式策略、复跑与恢复"),
        (test_new_workbooks, "自定义列和工作表、负数与冲突、错误配置"),
        (test_numeric_ids, "内置整数格式、补零、文本订单号及显式允许的冲突"),
        (test_order_paths, "获准工作区与目录跳转保护"),
    ):
        run.check(label, case)
    write(out / "开发自测.json", {"用例": run.tests, "命令": run.log})
    print(f"{len(run.tests)} 组通过，执行 {len(run.log)} 条真实子进程命令。证据：{out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()

