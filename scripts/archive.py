"""单项目开放档案。单文件原子更新和显式修订号用于保护已保存资料。"""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from analysis import analyze, decimal, fields, listed, obj, pilot, slug, text

VERSION = "1.0.2"
READABLE_VERSIONS = ("1.0.0", "1.0.1", VERSION)
MODES = ("极简", "引导", "高级")
RULES = {"review_days": 30, "formula_policy": "reject"}
STATE = "项目档案.json"
MAX_JSON = 32 * 1024 * 1024
SECRET_KEY = re.compile(
    r"password|passwd|credential|apikey|token|secret|privatekey|authorization|cookie|clientsecret|密码|口令|凭据|令牌|密钥",
    re.I,
)
SECRET_TEXT = re.compile(
    r"(?:\b(?:bearer|basic)\s+[A-Za-z0-9+=._/-]{8,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|(?:AKIA|ASIA)[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{32,}"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"
    r"|[a-z][a-z0-9+.-]*://[^/\s@:]+:[^/\s@]+@"
    r"|(?:^|[\s?&#;])(?:[A-Z0-9]+_)*(?:API_KEY|ACCESS_TOKEN|REFRESH_TOKEN|SECRET_ACCESS_KEY|PASSWORD|PRIVATE_KEY)\s*=\s*[^\s,;]+"
    r"|(?:\b(?:pwd|pass(?:word|wd)?|(?:access|refresh|auth|bot)[-_ ]?token|token|api[-_ ]?key|"
    r"(?:client|aws[-_ ]?secret[-_ ]?access)[-_ ]?key|client[-_ ]?secret|cookie|authorization)\b"
    r"|密码|口令|令牌|密钥|凭据)[\s\"']*[:：=]\s*[\"']?[^\s\"',}\]]+)", re.I,
)


def inspect_secrets(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if SECRET_KEY.search(re.sub(r"[_\s-]", "", key)):
                raise ValueError("资料含疑似凭据字段，请在源副本脱敏后重试")
            inspect_secrets(item)
    elif isinstance(value, list):
        for item in value:
            inspect_secrets(item)
    elif isinstance(value, str) and SECRET_TEXT.search(value):
        raise ValueError("资料含疑似明文凭据，请在源副本脱敏后重试")


def encoded(value, pretty=False):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False,
                       indent=2 if pretty else None, sort_keys=not pretty) + "\n").encode("utf-8")


def digest(value):
    return sha256(encoded(value)).hexdigest()


def file_digest(path):
    hasher = sha256()
    with path.open("rb") as handle:
        for part in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(part)
    return hasher.hexdigest()


def reject_repeat(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 存在重复键")
    return result


def read(path):
    if path.stat().st_size > MAX_JSON:
        raise ValueError("JSON 超过 32 MiB 上限")
    raw = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_repeat)
    inspect_secrets(raw)
    return raw


def path_clean(path):
    path = Path(os.path.abspath(path))
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("拒绝通过符号链接或重解析点访问工作档案")
    return path


def atomic(path, data, create=False):
    """同目录发布。新建模式使用硬链接取得原子拒绝覆盖语义。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".写入-", delete=False) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if create:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def elapsed_days(iso):
    elapsed = date.today() - date.fromisoformat(iso[:10])
    return elapsed.days


def settings(raw):
    raw = fields(raw, RULES, "规则")
    if set(raw) != set(RULES):
        raise ValueError("规则字段不完整")
    if type(raw["review_days"]) is not int or not 1 <= raw["review_days"] <= 3650:
        raise ValueError("复查间隔须为 1 到 3650 的整数天")
    if raw["formula_policy"] not in ("reject", "cached"):
        raise ValueError("公式策略须为 reject 或 cached")
    return raw


def relative(value):
    value = text(value, "证据相对路径")
    if "\\" in value or any(segment in ("", ".", "..") for segment in value.split("/")) or ":" in value:
        raise ValueError("证据路径须在项目内，使用正斜线分隔")
    return value


def tool_record(raw):
    raw = fields(raw, ("title", "version", "files", "next"), "工具记录")
    files = obj(raw.get("files"), "工具证据")
    if not files:
        raise ValueError("至少登记一项产物证据")
    for file, checksum in files.items():
        relative(file)
        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError("工具证据须提供小写 SHA-256")
    text(raw.get("title"), "工具名称")
    text(raw.get("version"), "工具版本")
    text(raw.get("next"), "待办")


def raw_record(kind, raw):
    inspect_secrets(raw)
    if kind == "survey":
        return analyze(raw)
    if kind == "pilot":
        return pilot(raw)
    if kind == "tool":
        tool_record(raw)
        return raw
    if kind == "integration":
        integration(raw)
        return raw
    raise ValueError("未知资料类型")


def integration(raw):
    allowed = ("title", "scope", "owner", "interface", "permissions", "data_mapping", "risks",
               "trial", "acceptance", "rollback_trigger", "rollback_steps", "dependencies")
    raw = fields(raw, allowed, "集成方案")
    for key in ("title", "scope", "owner", "interface", "rollback_trigger"):
        text(raw.get(key), key)
    for key in ("permissions", "data_mapping", "risks", "trial", "acceptance", "rollback_steps", "dependencies"):
        values = listed(raw.get(key), key)
        if not values:
            raise ValueError(f"{key}需要至少一项")
        for value in values:
            text(value, key)


def verified_archive(raw):
    inspect_secrets(raw)
    raw = fields(raw, ("format", "product", "version", "data", "sha256"), "备份封装")
    if raw.get("format") != 1 or raw.get("product") != "automation-advisor" or raw.get("version") not in READABLE_VERSIONS:
        raise ValueError("档案格式或产品版本不匹配")
    state = raw.get("data")
    if raw.get("sha256") != digest(state):
        raise ValueError("内容校验失败，未恢复")
    check_state(state)
    return state


def check_state(state):
    state = fields(state, ("project", "revision", "mode", "rules", "items", "history"), "项目档案")
    slug(state.get("project"))
    if state.get("mode") not in MODES:
        raise ValueError("档案模式无效")
    settings(state.get("rules"))
    check_items(state.get("items"))
    history = listed(state.get("history"), "修订历史")
    if type(state.get("revision")) is not int or state["revision"] != len(history) or not history:
        raise ValueError("历史修订数不一致")
    for index, entry in enumerate(history, 1):
        entry = fields(entry, ("revision", "time", "mode", "rules", "items", "action"), "历史事件")
        if entry.get("revision") != index or entry.get("mode") not in MODES:
            raise ValueError("历史修订次序或模式错误")
        datetime.fromisoformat(entry.get("time", ""))
        text(entry.get("action"), "历史动作")
        settings(entry.get("rules"))
        check_items(entry.get("items"))
    if any(state[key] != history[-1][key] for key in ("mode", "items", "rules")):
        raise ValueError("档案现状与最近修订不一致")


def check_items(items):
    for key, item in obj(items, "资料清单").items():
        slug(key)
        item = fields(item, ("kind", "saved", "payload"), "资料记录")
        datetime.fromisoformat(item.get("saved", ""))
        raw_record(item.get("kind"), item.get("payload"))


def wrapped(state):
    return {"format": 1, "product": "automation-advisor", "version": VERSION, "data": state, "sha256": digest(state)}


def save_state(root, state, create=False):
    data = encoded(wrapped(state), pretty=True)
    if len(data) > MAX_JSON:
        raise ValueError("项目档案超过 32 MiB，请先导出并缩小资料范围")
    atomic(path_clean(root / STATE), data, create=create)


def record_event(state, action):
    state["revision"] = len(state["history"]) + 1
    state["history"].append({
        "revision": state["revision"], "time": now(), "action": action, "mode": state["mode"],
        "rules": dict(state["rules"]), "items": dict(state["items"]),
    })


def open_state(root, project):
    state = verified_archive(read(path_clean(root / STATE)))
    if state["project"] != slug(project):
        raise ValueError("项目标识与档案不匹配")
    return state


@contextmanager
def locked(root):
    lock = root / ".advisor-write"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("项目写入锁存在，请核对其他进程或中断记录") from exc
    try:
        yield
    finally:
        lock.rmdir()


def initialize(root, project, mode):
    project = slug(project)
    root.mkdir(exist_ok=True)
    with locked(root):
        if set(child.name for child in root.iterdir()) != {".advisor-write"}:
            raise ValueError("请为新项目选择空目录")
        state = {"project": project, "mode": mode, "rules": dict(RULES), "items": {}, "history": []}
        record_event(state, "建立项目")
        save_state(root, state, create=True)
    return state


def status(state):
    return {"项目": state["project"], "修订": state["revision"], "模式": state["mode"],
            "规则": state["rules"], "资料": {k: v["kind"] for k, v in state["items"].items()},
            "历史": [{"修订": e["revision"], "日期": e["time"], "动作": e["action"]} for e in state["history"]]}


def maintenance(root, state):
    seen, findings, step_ids = {}, [], set()
    for item in state["items"].values():
        if item["kind"] == "survey":
            step_ids.update(step["id"] for step in item["payload"]["steps"])
    for key, item in state["items"].items():
        age = elapsed_days(item["saved"])
        if age >= state["rules"]["review_days"]:
            findings.append({"记录": key, "问题": "超过复查间隔", "天": age})
        signature = digest([item["kind"], item["payload"]])
        if signature in seen:
            findings.append({"记录": key, "问题": "相同资料已另存", "重复项": seen[signature]})
        seen[signature] = key
        data = item["payload"]
        if item["kind"] == "pilot" and data["step_id"] not in step_ids:
            findings.append({"记录": key, "问题": "缺少关联步骤", "编号": data["step_id"]})
        if item["kind"] == "tool":
            for name, expected in data["files"].items():
                try:
                    target = path_clean(root / relative(name))
                    matches = target.is_file() and file_digest(target) == expected
                except (OSError, ValueError):
                    matches = False
                if not matches:
                    findings.append({"记录": key, "问题": "工具证据缺失、变化或不可读", "文件": name})
    occurrences = {}
    for key, item in state["items"].items():
        if item["kind"] == "survey":
            for step in item["payload"]["steps"]:
                occurrences.setdefault(step["id"], []).append((key, digest(step)))
    for step, entries in occurrences.items():
        if len({signature for _, signature in entries}) > 1:
            findings.append({"问题": "同编号步骤的定义冲突", "编号": step, "记录": [key for key, _ in entries]})
    return {"项目": state["project"], "当前修订": state["revision"], "结构与历史": "校验通过",
            "发现": findings, "处理": "保留现状，按条复核后再更改或备份"}

