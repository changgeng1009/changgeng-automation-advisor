"""自动化机会分析师命令行。执行前请进入获准的隔离目录。"""
import argparse
from copy import deepcopy
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import tempfile

import archive as store
from analysis import FIELDS, analyze, display, pilot, slug, text

KINDS = ("survey", "pilot", "tool", "integration")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"参数有误。{message}\n请运行 --help 查看可用参数。\n")


def parser():
    cli = Parser(description="自动化机会分析师。分析、复盘及管理本地项目档案。")
    cli.add_argument("--root", type=Path, help="独立项目目录")
    cli.add_argument("--project", help="项目标识；须与档案一致")
    cmd = cli.add_subparsers(dest="command", required=True)
    for name, label in (
        ("analyze", "计算调查结果与机会优先级"), ("pilot", "对实测样本作试点复盘"),
        ("integration", "整理复杂项目实施方案"),
    ):
        item = cmd.add_parser(name, help=label)
        item.add_argument("input", type=Path, help="已脱敏 JSON")
        item.add_argument("--format", choices=("json", "md"), default="json")
        item.add_argument("--out", type=Path, help="新输出文件，省略时输出至终端")
    cap = cmd.add_parser("capabilities", help="验证当前本地运行时及获准目录")
    cap.add_argument("--probe-write", action="store_true", help="在 --root 下实际写入临时探针")
    init = cmd.add_parser("init", help="用空目录建立项目")
    init.add_argument("--mode", choices=store.MODES, default="极简")
    cmd.add_parser("status", help="查看当前资料和修订记录")
    cmd.add_parser("resume", help="回读并维护当前资料，给出下一步")
    cmd.add_parser("maintain", help="检查版本、重复、冲突、过时和证据引用")
    mode = cmd.add_parser("mode", help="切换使用体验")
    mode.add_argument("value", choices=store.MODES)
    configure = cmd.add_parser("configure", help="保存项目规则")
    configure.add_argument("--review-days", type=int)
    configure.add_argument("--formula-policy", choices=("reject", "cached"))
    attach = cmd.add_parser("put", help="保存一份已获准的脱敏资料")
    attach.add_argument("kind", choices=KINDS)
    attach.add_argument("id")
    attach.add_argument("input", type=Path)
    show = cmd.add_parser("show", help="读取当前记录和计算结果")
    show.add_argument("id")
    back = cmd.add_parser("rollback", help="预览或恢复指定修订的规则")
    back.add_argument("revision", type=int)
    back.add_argument("--apply", action="store_true")
    purge = cmd.add_parser("purge", help="预览或删除当前及历史中同编号记录")
    purge.add_argument("id")
    purge.add_argument("--apply", action="store_true")
    for name in ("mode", "configure", "put", "rollback", "purge"):
        cmd.choices[name].add_argument("--expect", type=int, help="改动前从 status 读取的当前修订号")
    backup = cmd.add_parser("backup", help="预览或导出完整脱敏档案")
    backup.add_argument("output", type=Path)
    backup.add_argument("--apply", action="store_true")
    restore = cmd.add_parser("restore", help="预览或恢复到新建空目录")
    restore.add_argument("input", type=Path)
    restore.add_argument("--apply", action="store_true")
    return cli


def output(result, target=None):
    payload = result if isinstance(result, str) else store.encoded(result, pretty=True).decode()
    if target:
        store.atomic(store.path_clean(target), payload.encode("utf-8"), create=True)
    else:
        sys.stdout.write(payload)


def markdown(value, level=1):
    """将开放结果展开为可读 Markdown，保持所有证据及数值。"""
    if isinstance(value, dict):
        lines = []
        for key, data in value.items():
            if isinstance(data, (dict, list)):
                lines.extend([f"{'#' * min(level, 6)} {key}", "", markdown(data, level + 1)])
            else:
                single = str(data).replace("\r", " ").replace("\n", " ")
                lines.append(f"- {key}　{single if data is not None else '待核对'}")
        return "\n".join(lines) + "\n"
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                lines.append(markdown(item, level))
                lines.append("")
            else:
                lines.append(f"- {item}")
        return "\n".join(lines) + "\n"
    return str(value)


def plan(raw):
    store.integration(raw)
    return {
        "项目": raw["title"], "状态": "实施方案，等待隔离试点和正式批准",
        "范围": raw["scope"], "负责人": raw["owner"], "接口依据": raw["interface"],
        "前置依赖": raw["dependencies"], "最小权限及审批": raw["permissions"],
        "数据映射和对照口径": raw["data_mapping"], "风险与停止条件": raw["risks"],
        "试点步骤": raw["trial"], "验收清单": raw["acceptance"],
        "回退": {"触发条件": raw["rollback_trigger"], "执行与对账": raw["rollback_steps"]},
    }


def nodes(args):
    project = slug(args.project)
    if args.root is None:
        raise ValueError("需要 --root 指定项目目录")
    return store.path_clean(args.root), project


def capability(args):
    report = {
        "L1": "由宿主使用访谈与纸面模板；脚本无法检测对话权限",
        "L2": {"读取": "未验证", "写入": "未验证"},
        "L3": {"Python": ".".join(str(x) for x in sys.version_info[:3]), "本地计算": "未验证"},
        "L4": "无依赖；未连接外部接口。工具权限和真实调用在方案中逐项核对",
        "可选": {"联网": "未调用", "Git": "无依赖", "定时": "由宿主验证和授权", "多 Agent": "由宿主验证"},
    }
    if display(Decimal("60") / Decimal("4")) == "15":
        report["L3"]["本地计算"] = "已运行 Python 十进制计算"
    if args.root is not None:
        root = store.path_clean(args.root)
        try:
            with os.scandir(root) as entries:
                next(entries, None)
            report["L2"]["读取"] = "目录可列出"
        except OSError as exc:
            report["L2"]["读取"] = f"受阻（系统错误编号 {exc.errno}）"
        if args.probe_write:
            try:
                with tempfile.TemporaryDirectory(dir=root, prefix=".advisor-probe-") as probe:
                    path = Path(probe) / "探针.txt"
                    path.write_text("验证", encoding="utf-8")
                    if path.read_text(encoding="utf-8") != "验证":
                        raise ValueError("探针读回不一致")
                report["L2"]["写入"] = "已写入、读回并清理探针"
            except OSError as exc:
                report["L2"]["写入"] = f"受阻（系统错误编号 {exc.errno}）"
    elif args.probe_write:
        raise ValueError("写探针需要 --root")
    return report


def undo(state, args):
    if not 1 <= args.revision <= state["revision"]:
        raise ValueError("历史修订不存在")
    previous = state["history"][args.revision - 1]["rules"]
    changed = {
        key: {"当前": state["rules"][key], "恢复后": value}
        for key, value in previous.items() if state["rules"][key] != value
    }
    result = {"待恢复规则": changed, "现有资料保留": list(state["items"]), "当前模式": state["mode"]}
    if args.apply and changed:
        state["rules"] = dict(previous)
    return result


def remove_record(state, args):
    key = slug(args.id)
    count = sum(key in event["items"] for event in state["history"])
    result = {"记录": key, "当前存在": key in state["items"], "受影响历史版本数": count,
              "后果": "删除后无法从本项目恢复该资料；既有备份和独立产物需单独处理"}
    if args.apply:
        state["items"].pop(key, None)
        for event in state["history"]:
            event["items"].pop(key, None)
    return result


def apply_change(state, args):
    command = args.command
    if command == "rollback":
        return undo(state, args)
    if command == "purge":
        return remove_record(state, args)
    if command == "mode":
        state["mode"] = args.value
    if command == "configure":
        rule = dict(state["rules"])
        for key in rule:
            if getattr(args, key) is not None:
                rule[key] = getattr(args, key)
        state["rules"] = store.settings(rule)
    if command == "put":
        key = slug(args.id)
        data = store.read(args.input)
        store.raw_record(args.kind, data)
        previous = state["items"].get(key)
        if previous and previous["kind"] != args.kind:
            raise ValueError("同编号已有其他资料种类")
        if previous is None or previous["payload"] != data:
            state["items"][key] = {"kind": args.kind, "payload": data, "saved": store.now()}
    return {}


def mutate(root, project, args):
    if args.command in ("rollback", "purge") and not args.apply:
        state = store.open_state(root, project)
        return {**apply_change(state, args), "状态": "预览", "当前修订": state["revision"]}
    with store.locked(root):
        state = store.open_state(root, project)
        original = deepcopy(state)
        result = apply_change(state, args)
        if state == original:
            return {**result, "状态": "无变更", "当前修订": state["revision"]}
        if args.expect != original["revision"]:
            raise ValueError(f"修订已变或未核对修订。请用 --expect {original['revision']} 重试")
        actions = {
            "mode": "切换模式", "configure": "更改规则", "put": "保存资料",
            "rollback": "回退规则", "purge": "清除指定记录",
        }
        detail = args.id if hasattr(args, "id") else str(args.revision) if args.command == "rollback" else ""
        store.record_event(state, (actions[args.command] + " " + detail).strip())
        store.save_state(root, state)
    return {**result, "状态": "已保存", "当前修订": state["revision"]}


def restore(root, project, args):
    envelope = store.read(args.input)
    imported = store.verified_archive(envelope)
    if imported["project"] != project:
        raise ValueError("迁移档案的项目标识不符")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("恢复目标须为空目录，保护已有档案")
    if args.apply:
        root.mkdir(exist_ok=True)
        with store.locked(root):
            if set(child.name for child in root.iterdir()) != {".advisor-write"}:
                raise ValueError("目标目录已有活动文件")
            store.save_state(root, imported, create=True)
    return {"状态": "已恢复" if args.apply else "预览", **store.status(imported),
            "来源发行版": envelope["version"], "目标发行版": store.VERSION,
            "迁移范围": "脱敏资料、偏好、规则、历史及审批记录引用会迁移",
            "外部文件及授权": "外部证据文件、凭据和实际操作授权不迁移，接续前在目标端核对"}


def backup(state, args):
    target = store.path_clean(args.output)
    if target.exists():
        raise ValueError("备份目标已存在，请选择新文件")
    payload = store.wrapped(state)
    store.inspect_secrets(payload)
    if args.apply:
        output(payload, target)
    return {"状态": "已备份" if args.apply else "预览", **store.status(state),
            "内容摘要": payload["sha256"], "目标": str(target),
            "范围": "包含脱敏资料、规则、偏好、历史、工具证据引用和待办。核对可共享历史后再导出"}


def execute(args):
    action = args.command
    if action in ("analyze", "pilot", "integration"):
        source = store.read(args.input)
        report = {"analyze": analyze, "pilot": pilot, "integration": plan}[action](source)
        payload = markdown(report) if args.format == "md" else report
        if args.out:
            output(payload, args.out)
            return {"状态": "已保存", "产物": str(args.out)}
        return payload
    if action == "capabilities":
        return capability(args)
    root, project = nodes(args)
    if action == "init":
        return store.status(store.initialize(root, project, args.mode))
    if action == "restore":
        return restore(root, project, args)
    if action in ("mode", "configure", "put", "rollback", "purge"):
        return mutate(root, project, args)
    state = store.open_state(root, project)
    if action == "status":
        return store.status(state)
    if action == "backup":
        return backup(state, args)
    if action == "show":
        item = state["items"].get(slug(args.id))
        if item is None:
            raise ValueError("当前项目没有该资料")
        report = plan(item["payload"]) if item["kind"] == "integration" else store.raw_record(item["kind"], item["payload"])
        return {"修订": state["revision"], "记录": item, "复算": report}
    check = store.maintenance(root, state)
    if action == "resume":
        return {**store.status(state), "维护": check,
                "下一步": ["核对当前目录与授权", "从现有资料和证据继续；先核查断点和待补项"],
                "调查计数": len(FIELDS)}
    return check


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        output(execute(parser().parse_args()))
    except (OSError, ValueError, TypeError, RecursionError, KeyboardInterrupt) as exc:
        sys.stderr.write(f"执行未完成：{exc or '执行被中断'}\n")
        sys.exit(2)

