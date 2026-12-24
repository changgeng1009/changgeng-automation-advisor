"""把业务配置和可分离订单运行件生成一个独立 Python 文件。"""
import argparse
import json
from pathlib import Path
import sys

import archive
from orders import VERSION, direct_file, read_profile


def generate(args):
    config_path = direct_file(args.profile)
    archive.read(config_path)
    options = read_profile(config_path)
    if args.root is not None:
        if args.project is None:
            raise ValueError("使用档案规则时需要 --project")
        state = archive.open_state(archive.path_clean(args.root), args.project)
        options["formula_policy"] = state["rules"]["formula_policy"]
    elif args.project is not None:
        raise ValueError("使用 --project 时需要 --root")
    archive.inspect_secrets(options)
    folder = Path(__file__).resolve().parent
    source = (folder / "orders.py").read_text(encoding="utf-8")
    marker = "EMBEDDED_PROFILE = None"
    if source.count(marker) != 1:
        raise ValueError("订单运行件占位符失效")
    # repr 只接收已验证的内置 JSON 类型，保持生成结果为数据字面量。
    source = source.replace(marker, f"EMBEDDED_PROFILE = {options!r}", 1)
    terms = (folder.parent / "references" / "生成订单工具授权.txt").read_text(encoding="utf-8")
    prefix = "".join(f"# {line}\n" for line in terms.splitlines())
    product = archive.path_clean(args.out)
    if product.suffix.lower() != ".py":
        raise ValueError("生成件须保存为 .py 文件")
    program = prefix + "\n" + source
    compile(program, str(product), "exec")
    archive.atomic(product, program.encode("utf-8"), create=True)
    return {"状态": "已生成并完成语法检查，待用隔离工作副本验证", "版本": VERSION,
            "产物": str(product), "SHA-256": archive.file_digest(product), "公式策略": options["formula_policy"]}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="生成可离包独立运行的订单核对工具。")
    parser.add_argument("--profile", type=Path, required=True, help="配置 JSON")
    parser.add_argument("--out", type=Path, required=True, help="新建 Python 文件")
    parser.add_argument("--root", type=Path, help="可选。采用已存档的公式策略")
    parser.add_argument("--project", help="采用已存档规则的项目标识")
    try:
        print(json.dumps(generate(parser.parse_args()), ensure_ascii=False, indent=2))
    except (ValueError, OSError, SyntaxError, TypeError) as exc:
        sys.stderr.write(f"生成未完成：{exc}\n")
        sys.exit(2)

