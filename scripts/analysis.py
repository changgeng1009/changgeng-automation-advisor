"""流程调查、测算、技术比较与试点复盘。"""
from datetime import date
from decimal import Decimal, getcontext, InvalidOperation, ROUND_HALF_UP
import re

getcontext().prec = max(64, getcontext().prec)

# 月为统一口径。一次性工时与一次性现金分别录入。
FIELDS = {
    "runs_month": "统计至少一个代表周期的批次量，再折算月均",
    "manual_minutes": "在旧流程对普通批次计时，含原有返工",
    "automated_minutes": "在试点记录普通批次的人工作业与复核时间",
    "exception_rate": "用触发人工例外的批次除以试点批次（0 到 1）",
    "exception_minutes": "记录每个异常在普通流程之外增加的处理分钟",
    "maintenance_hours": "记录每月排障、复查和维护工时",
    "setup_hours": "记录一次性设计、实施和验收工时",
    "training_hours": "记录一次性培训的参与人时合计",
    "hour_value": "由使用方确认可再分配工时的单位机会价值",
    "cash_saved_month": "核对每月可实际避免的现金支出，凭合同或付款记录",
    "cash_run_month": "核对每月新增许可、运行与外包维护支出",
    "cash_setup": "核对一次性采购、实施和现金培训费用",
}
OPTIONS = {
    "现有软件": "先在现有许可内核对批处理、导入导出与审核记录。",
    "公式": "验证公式范围、空值及版本兼容，锁定输入和复核列。",
    "脚本": "定义数据契约、幂等键、异常档及可重跑的测试副本。",
    "AI工具": "验证数据流向、引用和人工复核，抽样测误判与费用。",
    "系统集成": "核对正式接口合同、测试租户、最小权限、审计和回退。",
    "维持现状": "用现行耗时、质量和费用作为对照，等待关键前提成立。",
}
RISK = {"低": 0, "中": 1, "高": 2}
STEP_MODES = {
    "自动化候选": "规则明确、重复执行且结果可核对。先用副本验证。",
    "人工复核": "存在例外、判断条件或较高影响，自动化只做辅助。",
    "保留人工": "审批、不可逆决策或依据不足，保留人工责任。",
}
MONTHLY_TIME = ("runs_month", "manual_minutes", "automated_minutes",
                "exception_rate", "exception_minutes", "maintenance_hours")
SETUP_TIME = ("setup_hours", "training_hours")
MONTHLY_CASH = ("cash_saved_month", "cash_run_month")


def obj(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label}需要对象")
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}需要非空文本")
    return value.strip()


def listed(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label}需要列表")
    return value


def fields(value, allowed, label):
    value = obj(value, label)
    extra = sorted(set(value) - set(allowed))
    if extra:
        raise ValueError(f"{label}存在未定义字段：{', '.join(extra)}")
    return value


def slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value):
        raise ValueError("标识使用 1–48 位小写英文、数字、连字符或下划线")
    return value


def decimal(value, label):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"{label}需要数字")
    raw = str(value)
    if not re.fullmatch(r"[+]?[0-9]{1,12}(?:\.[0-9]{1,8})?", raw):
        raise ValueError(f"{label}需要非负数字，整数最多 12 位、小数最多 8 位")
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{label}需要非负数字") from exc


def display(value):
    return format(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize(), "f")


def months(cost, net):
    if net <= 0:
        return {"状态": "无有限回本期", "月": None}
    return {"状态": "可按当前口径计算", "月": display(cost / net)}


def measure(raw):
    raw = fields(raw, FIELDS, "测算")
    values, evidence, missing = {}, {}, {}
    for key, collection in FIELDS.items():
        item = raw.get(key)
        if item is None:
            missing[key] = collection
            continue
        item = fields(item, ("value", "kind", "source"), key)
        if item.get("kind") not in ("实测", "预期"):
            raise ValueError(f"{key}须标明实测或预期")
        source = text(item.get("source"), f"{key}的来源")
        value = decimal(item.get("value"), key)
        if key == "exception_rate" and value > 1:
            raise ValueError("异常比例必须介于 0 和 1")
        values[key] = value
        evidence[key] = {"值": str(value), "性质": item["kind"], "来源": source}
    return values, evidence, missing


def evaluation(values, evidence, missing, keys, calculate):
    if any(key not in values for key in keys):
        return {"性质": "待补数据", "待补": {k: missing[k] for k in keys if k in missing}}
    kind = "实测口径" if all(evidence[k]["性质"] == "实测" for k in keys) else "预期口径"
    return {"性质": kind, **calculate(*(values[key] for key in keys))}


def net_hours(runs, manual, automated, rate, exception, maintenance):
    return runs * (manual - automated - rate * exception) / 60 - maintenance


def time_values(runs, manual, automated, rate, exception, maintenance):
    return {
        "每月人工基准小时": display(runs * manual / 60),
        "每月试点普通工时": display(runs * automated / 60),
        "每月试点异常工时": display(runs * rate * exception / 60),
        "每月维护小时": display(maintenance),
        "每月净节省小时": display(net_hours(runs, manual, automated, rate, exception, maintenance)),
    }


def opportunity(runs, manual, automated, rate, exception, maintenance, hourly):
    net = net_hours(runs, manual, automated, rate, exception, maintenance)
    return {"每月工时机会价值": display(net * hourly)}


def cash(saved, run):
    return {
        "每月可避免现金支出": display(saved), "每月新增现金支出": display(run),
        "每月净现金节省": display(saved - run),
    }


def recovery_period(values, evidence, missing, monthly_keys, setup_keys, net_value):
    needed = monthly_keys + setup_keys
    if all(key in values for key in monthly_keys):
        net = net_value(*(values[key] for key in monthly_keys))
        if net <= 0:
            # 月净值已足以判定，非正收益不受一次性投入缺项影响。
            return evaluation(values, evidence, missing, monthly_keys, lambda *_: months(0, net))
    outcome = evaluation(
        values, evidence, missing, needed,
        lambda *items: months(sum(items[len(monthly_keys):]), net_value(*items[:len(monthly_keys)])),
    )
    if "待补" in outcome:
        return {**outcome, "状态": "待补数据", "月": None}
    return outcome


def calculate(values, sources, missing):
    data = (values, sources, missing)
    time = evaluation(*data, MONTHLY_TIME, time_values)
    value = evaluation(*data, MONTHLY_TIME + ("hour_value",), opportunity)
    cash_flow = evaluation(*data, MONTHLY_CASH, cash)
    for record, label, key in (
        (time, "一次性实施小时", "setup_hours"),
        (time, "一次性培训小时", "training_hours"),
        (cash_flow, "一次性现金投入", "cash_setup"),
    ):
        if key in values:
            record[label] = display(values[key])
    value["一次性机会成本"] = evaluation(
        *data, SETUP_TIME + ("hour_value",),
        lambda setup, training, hourly: {"金额": display((setup + training) * hourly)},
    )
    if "金额" in value["一次性机会成本"]:
        value["一次性工时机会成本"] = value["一次性机会成本"]["金额"]
    time["工时平衡期"] = recovery_period(*data, MONTHLY_TIME, SETUP_TIME, net_hours)
    cash_flow["现金回本期"] = recovery_period(
        *data, MONTHLY_CASH, ("cash_setup",), lambda saved, run: saved - run,
    )
    return time, value, cash_flow


def classification(step):
    risk = step.get("risk")
    if risk not in RISK:
        raise ValueError("风险使用低、中、高")
    judgement = step.get("judgement")
    if judgement not in ("规则", "需复核", "人工决定"):
        raise ValueError("判断方式使用规则、需复核、人工决定")
    status = "自动化候选"
    if judgement == "人工决定":
        status = "保留人工"
    elif judgement == "需复核" or risk != "低":
        status = "人工复核"
    return {"处理建议": status, "系统依据": STEP_MODES[status]}


def compare(step):
    supplied = fields(step.get("options", {}), OPTIONS, "技术选型")
    result = {}
    for name, check in OPTIONS.items():
        record = supplied.get(name)
        if record is None:
            result[name] = {"状态": "待核对", "检查": check}
            continue
        record = fields(record, ("status", "cost", "prerequisite", "evidence"), name)
        if record.get("status") not in ("可试点", "受阻", "不适用"):
            raise ValueError(f"{name}的状态须标明可试点、受阻或不适用")
        result[name] = {
            "状态": record["status"], "成本": text(record.get("cost"), f"{name}成本"),
            "前提": text(record.get("prerequisite"), f"{name}前提"),
            "依据": text(record.get("evidence"), f"{name}依据"), "检查": check,
        }
    return result


def analyze_step(step):
    step = fields(step, ("id", "name", "risk", "judgement", "difficulty", "evidence", "dependencies",
                         "preferred", "options", "measurement"), "流程步骤")
    difficulty = step.get("difficulty")
    if difficulty not in RISK:
        raise ValueError("难度使用低、中、高")
    chosen = step.get("preferred", "维持现状")
    if chosen not in OPTIONS:
        raise ValueError("首选方案须来自技术比较")
    alternatives = compare(step)
    values, sources, missing = measure(step.get("measurement", {}))
    t, o, c = calculate(values, sources, missing)
    category = classification(step)
    dependencies = [
        text(x, "待满足依赖") for x in listed(step.get("dependencies", []), "待满足依赖")
    ]
    phase = "保留现行流程"
    if chosen != "维持现状" and category["处理建议"] != "保留人工":
        phase = "补齐资料或前提"
        if not dependencies and alternatives[chosen]["状态"] == "可试点":
            gain = [Decimal(result[key]) for result, key in ((t, "每月净节省小时"), (c, "每月净现金节省")) if key in result]
            if any(amount > 0 for amount in gain):
                phase = "隔离试点" if chosen != "系统集成" and step["risk"] != "高" else "集成方案与受控试点"
            elif len(gain) == 2:
                phase = "保留现行流程"
    return {
        "编号": slug(step.get("id")), "步骤": text(step.get("name"), "步骤名称"), "风险": step["risk"],
        "难度": difficulty, "判断": step["judgement"], "调查来源": text(step.get("evidence"), "调查来源"),
        **category, "首选": chosen, "技术比较": alternatives, "未满足依赖": dependencies, "阶段": phase,
        "输入依据": sources, "采集办法": missing, "工时": t, "机会价值": o, "现金": c,
    }


def rank(row):
    phases = ("隔离试点", "集成方案与受控试点", "补齐资料或前提", "保留现行流程")
    time = row["工时"]
    cash_flow = row["现金"]
    return (
        phases.index(row["阶段"]), RISK[row["风险"]], RISK[row["难度"]], len(row["未满足依赖"]),
        -Decimal(time.get("每月净节省小时", "0")), -Decimal(cash_flow.get("每月净现金节省", "0")),
        Decimal(cash_flow.get("一次性现金投入", "Infinity")),
        Decimal(time.get("一次性实施小时", "Infinity")) + Decimal(time.get("一次性培训小时", "Infinity")),
        row["编号"],
    )


def analyze(raw):
    raw = fields(raw, ("title", "scope", "software", "budget", "constraints", "sources", "steps", "currency"), "调查")
    steps = [analyze_step(step) for step in listed(raw.get("steps"), "流程步骤")]
    ids = [step["编号"] for step in steps]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("至少需要一个步骤，编号须唯一")
    source = [text(item, "来源") for item in listed(raw.get("sources", []), "来源")]
    currency = raw.get("currency", "CNY")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("货币须为三字母代码，所有金额应使用同一货币")
    return {
        "调查": {
            "项目": text(raw.get("title"), "项目名称"), "范围": text(raw.get("scope"), "工作范围"),
            "现有软件": text(raw.get("software"), "现有软件"), "预算": text(raw.get("budget"), "预算"),
            "约束": text(raw.get("constraints"), "约束"), "来源": source, "货币": currency,
        },
        "排序规则": "先按实施阶段、风险、难度和未满足依赖，再按月净工时、月净现金与一次性投入依次比较。未混加金额与工时。",
        "机会清单": sorted(steps, key=rank),
    }


def approval_date(value, label):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"{label}须为 YYYY-MM-DD")
    return date.fromisoformat(value)


def assess_approval(raw, step_id):
    """把审批证据的状态、适用范围和有效期与试点指标分开解释。"""
    if raw is None:
        return {"状态": "未提供", "说明": "等待推广批准"}
    if isinstance(raw, str):
        reference = text(raw, "历史审批引用")
        if reference.startswith(("审批拒绝", "已拒绝", "拒绝", "审批未通过", "不批准")):
            return {"状态": "已拒绝", "历史引用": reference, "说明": "推广申请已拒绝"}
        return {"状态": "待核对", "历史引用": reference, "说明": "等待推广批准，需核对审批记录"}
    raw = fields(raw, ("status", "scope", "source", "reviewer", "decided_on", "valid_until"), "推广审批")
    status = raw.get("status")
    if status not in ("待审核", "已拒绝", "已撤销", "已批准"):
        raise ValueError("推广审批状态须为待审核、已拒绝、已撤销或已批准")
    result = {"状态": status, "使用方提供的记录": raw}
    if status != "已批准":
        result["说明"] = {"待审核": "等待推广批准", "已拒绝": "推广申请已拒绝", "已撤销": "推广批准已撤销"}[status]
        return result
    scope = raw.get("scope")
    scope = fields({} if scope is None else scope, ("action", "step_id", "boundary"), "推广范围")
    boundary = scope.get("boundary")
    scope_matches = (
        scope.get("action") == "推广" and scope.get("step_id") == step_id
        and isinstance(boundary, str) and boundary.strip() not in ("", "无", "待定", "未定", "不适用", "不限", "全部")
    )
    documented = all(isinstance(raw.get(key), str) and raw[key].strip() for key in ("source", "reviewer"))
    decided = approval_date(raw.get("decided_on"), "决定日期")
    deadline = approval_date(raw.get("valid_until"), "截止日期")
    today = date.today()
    if not scope_matches or not documented or decided is None or decided > today:
        return {**result, "状态": "待核对", "说明": "等待推广批准，需核对本步骤范围、签收人和已生效依据"}
    if deadline is not None and deadline < decided:
        return {**result, "状态": "待核对", "说明": "等待推广批准，审批日期与期限不一致"}
    if deadline is not None and deadline < today:
        return {**result, "状态": "已过期", "说明": "推广审批已过期，需重新批准"}
    return {**result, "说明": "已记录本步骤的限范围批准，实施前核对当前权限"}


def pilot(raw):
    raw = fields(raw, ("title", "step_id", "plan", "thresholds", "samples", "approval"), "试点")
    plan = fields(raw.get("plan"), ("sample_rule", "baseline", "operator", "rollback"), "试点方案")
    plan = {key: text(plan.get(key), key) for key in ("sample_rule", "baseline", "operator", "rollback")}
    thresholds = fields(raw.get("thresholds"), ("min_samples", "min_saved_pct", "max_errors"), "验收阈值")
    minimum = decimal(thresholds.get("min_samples"), "最少样本")
    max_errors = decimal(thresholds.get("max_errors"), "允许错误数")
    saving = decimal(thresholds.get("min_saved_pct"), "节省比例百分数")
    if minimum < 1 or minimum % 1 or max_errors % 1 or saving > 100:
        raise ValueError("样本数为正整数、错误数为非负整数、比例取 0–100")
    ids, actual, expected, baseline, after, errors = set(), [], [], Decimal(0), Decimal(0), Decimal(0)
    for row in listed(raw.get("samples", []), "试点样本"):
        row = fields(row, ("id", "before", "after", "errors", "evidence", "kind"), "样本")
        sample_id = slug(row.get("id"))
        if sample_id in ids:
            raise ValueError(f"重复样本：{sample_id}")
        ids.add(sample_id)
        record = {"编号": sample_id, "证据": text(row.get("evidence"), "试点证据")}
        before = decimal(row.get("before"), "人工基准分钟")
        elapsed = decimal(row.get("after"), "试点人工分钟（含异常及复核）")
        error_count = decimal(row.get("errors"), "错误数")
        if error_count % 1:
            raise ValueError("错误数须为整数")
        record.update({"基准分钟": str(before), "试点分钟": str(elapsed), "错误数": str(error_count)})
        if row.get("kind") == "预期":
            expected.append(record)
            continue
        if row.get("kind") != "实测":
            raise ValueError("样本须标明实测或预期")
        actual.append(record)
        baseline += before
        after += elapsed
        errors += error_count
    pct = (baseline - after) * 100 / baseline if baseline else None
    step_id = slug(raw.get("step_id"))
    approval = assess_approval(raw.get("approval"), step_id)
    metrics = "仅有预期，等待实测试点" if not actual else "实测不足，继续采样"
    if len(actual) >= minimum and pct is not None:
        metrics = "未通过，修正并重测" if pct < saving or errors > max_errors else "指标通过"
    conclusion = f"{metrics}，{approval['说明']}" if metrics == "指标通过" else metrics
    return {
        "名称": text(raw.get("title"), "试点名称"), "步骤编号": step_id, "方案": plan,
        "阈值": {"最小样本": str(minimum), "最少节省百分比": str(saving), "允许错误数": str(max_errors)},
        "实测": actual, "预期": expected,
        "实测合计": {"基准分钟": display(baseline), "试点分钟": display(after), "错误数": display(errors),
                     "节省百分比": display(pct) if pct is not None else None},
        "指标判断": metrics, "推广审批": approval, "审批引用（使用方提供）": raw.get("approval"), "判断": conclusion,
    }

