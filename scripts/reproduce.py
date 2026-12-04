"""Run a reviewed CFD case bundle and compare profiles at published stations."""
import argparse
import bisect
import csv
import hashlib
import json
import math
import platform
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BUILTIN = Path(__file__).resolve().parents[1] / "cases" / "ghia-re100"
LABELS = {"within_tolerance": "满足预设容差", "outside_tolerance": "超出预设容差",
          "incomplete": "关键条件待确认，尚不能启动复现",
          "compared": "已对照，部分或全部指标未设容差", "failed": "运行或对照失败"}


def digest(path):
    with path.open("rb") as source:
        h = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def series(path, metrics):
    result = {key: {} for key in metrics}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"metric", "position", "value"} <= set(reader.fieldnames or []):
            raise ValueError(f"{path.name}: missing metric, position or value")
        for row in reader:
            key = row["metric"]
            if key not in metrics:
                raise ValueError(f"{path.name}:{reader.line_num}: unknown metric {key}")
            position, value = float(row["position"]), float(row["value"])
            if not all(map(math.isfinite, (position, value))) or position in result[key]:
                raise ValueError(f"{path.name}:{reader.line_num}: invalid or duplicate point")
            result[key][position] = value
    if not all(result.values()):
        raise ValueError(f"{path.name}: missing samples for a declared metric")
    return result


def interpolate(samples, axis, position):
    if position in samples:
        return samples[position]
    i = bisect.bisect_left(axis, position)
    if i == 0 or i == len(axis):
        raise ValueError(f"reference station {position} outside computed range")
    a, b = axis[i-1:i+1]
    return samples[a] + (samples[b] - samples[a]) * ((position - a) / (b - a))


def compare(metrics, reference, computed):
    rows, summaries = [], {}
    for key, rule in metrics.items():
        axis = sorted(computed[key])
        errors = []
        for p, ref in sorted(reference[key].items()):
            val = interpolate(computed[key], axis, p)
            err = val - ref
            if not math.isfinite(err):
                raise ValueError(f"nonfinite comparison for {key} at {p}")
            rows.append((key, p, ref, val, err))
            errors.append(abs(err))
        peak = max(errors)
        limit = rule.get("max_abs_error")
        summaries[key] = {"n": len(errors), "max_abs": peak,
                          "rmse": math.hypot(*errors) / math.sqrt(len(errors)),
                          "limit": limit, "passed": None if limit is None else peak <= limit}
    return summaries, rows


def comparison_status(scores):
    decisions = [item["passed"] for item in scores.values()]
    if False in decisions:
        return "outside_tolerance"
    if None in decisions:
        return "compared"
    return "within_tolerance"


def outcome(record, rows, out):
    status = record["status"]
    print(LABELS[status] + "  " + str(out / "report.md"))
    if "metrics" not in record:
        print(record["error"])
        return 3 if status == "incomplete" else 1
    metrics = record["metrics"]
    marks = [item["passed"] for item in metrics.values()]
    print(f"{len(rows)} 个参考点，{len(metrics)} 项指标；达标 {marks.count(True)} 项，"
          f"超限 {marks.count(False)} 项，未设容差 {marks.count(None)} 项。")
    if True in marks and (False in marks or None in marks):
        print("达标指标：" + "、".join(key for key, score in metrics.items() if score["passed"] is True))
    if record.get("conditional"):
        print("本次使用替代假设，适用条件见主报告。")
    if False in marks:
        # Keep the console small; the complete list of samples stays in report.md.
        shown = set()
        for key, position, _, _, error in rows:
            score = metrics[key]
            if score["passed"] is False and key not in shown and abs(error) == score["max_abs"]:
                shown.add(key)
                where = f"（对照表位置 {position:.9g}）" if score["n"] > 1 else ""
                print(f"{key}{where} 的最大绝对误差为 {score['max_abs']:.6g}，"
                      f"上限为 {score['limit']:.6g}。")
        return 2
    return 0


def markdown_row(values):
    def cell(value):
        return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")
    return "|" + "|".join(cell(value) for value in values) + "|"


def checksums(directory):
    return {p.relative_to(directory).as_posix(): digest(p)
            for p in sorted(directory.rglob("*")) if p.is_file()}


def write_solver_log(command, data, log_path, replacements):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    with subprocess.Popen(command, cwd=data, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as proc:
        with log_path.open("w", encoding="utf-8") as log:
            for line in proc.stdout:
                for path, label in replacements:
                    line = line.replace(str(path), label)
                log.write(line)
    return proc.returncode


def append_tables(lines, recipe, data):
    for table in recipe.get("report_tables", []):
        name = Path(table["file"])
        if name.is_absolute() or ".." in name.parts or name.suffix != ".csv":
            raise ValueError("report_tables needs a relative CSV inside data/")
        with (data / name).open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader, [])
            if not header:
                raise ValueError("empty report table: " + name.as_posix())
            lines.extend(["", "## " + table["title"], "", markdown_row(header),
                          markdown_row(["---"] * len(header))])
            for row in reader:
                if len(row) != len(header):
                    raise ValueError("inconsistent column count in " + name.as_posix())
                lines.append(markdown_row(row))


def validate(recipe):
    for key in ("paper", "source", "target", "reference_source", "tolerance_source"):
        if not isinstance(recipe.get(key), str) or not recipe[key].strip():
            raise ValueError(f"missing {key}")
    if not recipe.get("conditions") or not recipe.get("metrics"):
        raise ValueError("case needs conditions and comparison metrics")
    for condition in recipe["conditions"]:
        if not all(condition.get(k) for k in ("item", "status", "source")):
            raise ValueError("each condition needs item, status and source")
    for key, rule in recipe["metrics"].items():
        if not rule.get("unit") or not rule.get("definition"):
            raise ValueError(f"{key}: missing unit or definition")
        limit = rule.get("max_abs_error")
        if limit is not None and (isinstance(limit, bool) or not math.isfinite(limit) or limit < 0):
            raise ValueError(f"{key}: invalid max_abs_error")


def run(case, out, in_place=False):
    inputs, data = out / "inputs", out / "data"
    runner = out / "reproduce.py"
    if not in_place:
        shutil.copytree(case, inputs, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    if runner.resolve() != Path(__file__).resolve():
        with Path(__file__).open("rb") as source, runner.open("xb") as target:
            shutil.copyfileobj(source, target)
    manifest = {"status": "failed", "python": platform.python_version(),
                "system": platform.system(), "runner_sha256": digest(runner),
                "inputs_sha256": checksums(inputs),
                "replay_command": "python3 reproduce.py --case inputs --out ../replayed"}
    recipe = {}
    rows = []
    extra_lines = []
    replacements = [(inputs, "inputs"), (data, "data"), (out, "."), (Path(sys.executable), "python3")]
    try:
        recipe = json.loads((inputs / "case.json").read_text())
        validate(recipe)
        pending = [c["item"] for c in recipe["conditions"] if c["status"] == "待确认"]
        if pending:
            manifest["status"] = "incomplete"
            raise ValueError("待确认条件：" + "、".join(pending))
        manifest["conditional"] = any(c["status"] == "替代假设" for c in recipe["conditions"])
        metrics = recipe["metrics"]
        reference = series(inputs / "reference.csv", metrics)
        # The adapter gets the physical case resources in a disposable workspace.
        # Keep its reference table out of that workspace; this is not a security sandbox.
        with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
            physical = Path(scratch).resolve() / "inputs"
            generated = physical.parent / "data"
            generated.mkdir()
            shutil.copytree(inputs, physical, ignore=shutil.ignore_patterns("reference.csv", "reference.py"))
            cmd = [sys.executable, str(physical / "solve.py"), str(physical / "case.json"), str(generated)]
            replacements[:0] = [(physical, "inputs"), (generated, "data")]
            try:
                code = write_solver_log(cmd, generated, out / "solver.log", replacements)
            finally:
                generated.rename(data)
        manifest["solver_exit_code"] = code
        if code:
            raise ValueError(f"求解器退出码 {code}，见 solver.log")
        scores, rows = compare(metrics, reference, series(data / "profiles.csv", metrics))
        append_tables(extra_lines, recipe, data)
        with (out / "comparison.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("metric", "position", "reference", "computed", "signed_error"))
            writer.writerows(rows)
        manifest["metrics"] = scores
        manifest["status"] = comparison_status(scores)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        msg = str(exc)
        for path, label in replacements:
            msg = msg.replace(str(path), label)
        manifest["error"] = msg
    lines = ["# 论文算例复现报告", "", LABELS[manifest["status"]], ""]
    if manifest.get("conditional"):
        lines += ["本次采用替代假设，误差结论仅适用于下述条件。", ""]
    if isinstance(recipe, dict) and recipe.get("target"):
        lines += [str(recipe.get("paper", "")), "", str(recipe["target"]), "",
                  f"论文来源　{recipe.get('source', '')}", ""]
    if "metrics" in manifest:
        lines += ["|指标|单位|点数|最大绝对误差|RMSE|预设上限|", "|---|---|---:|---:|---:|---:|"]
        for key, score in manifest["metrics"].items():
            rule = recipe["metrics"][key]
            lines.append(markdown_row([rule["definition"], rule["unit"], score["n"],
                                       format(score["max_abs"], ".6g"), format(score["rmse"], ".6g"),
                                       score["limit"] if score["limit"] is not None else "未设"]))
        lines += ["", recipe["reference_source"], "", recipe["tolerance_source"], "",
                  "按参考位置线性插值，RMSE 对参考点等权。", "",
                  "|指标|位置|参考值|计算值|有符号误差（计算减参考）|绝对误差|",
                  "|---|---:|---:|---:|---:|---:|"]
        for key, pos, ref, val, error in rows:
            lines.append(markdown_row([key, *(format(x, ".9g") for x in (pos, ref, val, error, abs(error)))]))
        lines += extra_lines + ["", "[逐点误差](comparison.csv) · [求解日志](solver.log) · [计算数据](data/)",
                                "", "## 条件与依据", ""]
        lines += [f"- {c['status']}：{c['item']}（{c['source']}）" for c in recipe["conditions"]]
    else:
        lines.append(manifest["error"])
    lines += ["", "[输入快照](inputs/) · [运行记录](manifest.json)", "",
              "在本目录检查文件与记录是否一致：`python3 reproduce.py --verify-existing .`",
              "", "重新求解到新目录：`" + manifest["replay_command"] + "`", ""]
    (out / "report.md").write_text("\n".join(lines))
    files = [p for p in (out / "report.md", out / "comparison.csv", out / "solver.log") if p.exists()]
    manifest["files_sha256"] = {p.name: digest(p) for p in files}
    manifest["data_sha256"] = checksums(data)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return outcome(manifest, rows, out)


def verify(out):
    record = json.loads((out / "manifest.json").read_text())
    inputs = out / "inputs"
    files = ("report.md", "comparison.csv", "solver.log")
    extra = {p.name for p in out.iterdir()} - {"inputs", "data", "manifest.json", "reproduce.py", ".DS_Store", *files}
    if extra:
        raise ValueError("交付根目录出现未登记文件：" + ", ".join(sorted(extra)))
    if (checksums(inputs) != record["inputs_sha256"] or checksums(out / "data") != record["data_sha256"]
            or digest(out / "reproduce.py") != record["runner_sha256"]
            or {f: digest(out / f) for f in files if (out / f).exists()} != record["files_sha256"]):
        raise ValueError("文件与记录指纹不一致")
    status = record["status"]
    rows = []
    completed = status in {"compared", "within_tolerance", "outside_tolerance"}
    if status not in LABELS or completed != ("metrics" in record):
        raise ValueError("运行状态与指标记录不一致")
    if completed:
        recipe = json.loads((inputs / "case.json").read_text())
        validate(recipe)
        conditions = [c["status"] for c in recipe["conditions"]]
        if ("待确认" in conditions or ("替代假设" in conditions) != record.get("conditional")
                or record.get("solver_exit_code") != 0 or "error" in record):
            raise ValueError("完成状态与求解记录或工况条件不一致")
        metrics = recipe["metrics"]
        scores, rows = compare(metrics, series(inputs / "reference.csv", metrics),
                               series(out / "data/profiles.csv", metrics))
        if scores != record["metrics"] or comparison_status(scores) != status:
            raise ValueError("重算误差或容差结论与运行记录不一致")
        with (out / "comparison.csv").open(encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream)
            if next(reader, []) != ["metric", "position", "reference", "computed", "signed_error"]:
                raise ValueError("逐点误差表表头不符")
            for key, *values in rows:
                row = next(reader, [])
                if not row or row[0] != key or list(map(float, row[1:])) != values:
                    raise ValueError("逐点误差表与重新计算的结果不一致")
            if next(reader, None) is not None:
                raise ValueError("逐点误差表含多余记录")
    elif not record.get("error") or (out / "comparison.csv").exists():
        raise ValueError("未完成状态缺少错误记录或与已生成的比较表冲突")
    print("已在原目录核对记录。")
    return outcome(record, rows, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--case", type=Path, help="已审查的本地算例包目录")
    group.add_argument("--in-place", type=Path, help="就地使用只含 inputs/ 的交付目录")
    group.add_argument("--verify-existing", type=Path, help="在已有交付中只读复核文件和误差")
    parser.add_argument("--out", type=Path, help="新交付目录")
    args = parser.parse_args()
    if args.in_place or args.verify_existing:
        if args.out:
            parser.error("--out 仅适用于新交付")
        if args.verify_existing:
            try:
                return verify(args.verify_existing)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                parser.exit(1, f"校验失败：{exc}\n")
        out = args.in_place.resolve()
        if not (out / "inputs").is_dir() or {p.name for p in out.iterdir()} != {"inputs"}:
            parser.error("就地运行要求目录仅含 inputs/，防止混用旧结果")
        return run(out / "inputs", out, in_place=True)
    case = (args.case or BUILTIN).resolve()
    if not case.is_dir():
        parser.error(f"case directory not found: {case}")
    base = args.out.resolve() if args.out else Path("runs/paper-reproductions").resolve()
    if base == case or case in base.parents:
        parser.error("结果目录必须在算例包之外")
    if args.out:
        if base.exists():
            parser.error(f"结果目录已存在：{base}")
        base.mkdir(parents=True)
        out = base
    else:
        base.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(dir=base, prefix=case.name + "-"))
    return run(case, out)


if __name__ == "__main__":
    sys.exit(main())
