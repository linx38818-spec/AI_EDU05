"""Assemble and validate a review-only corpus. Code executes only in Docker."""
import argparse
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from difflib import SequenceMatcher
import hashlib
import io
import json
from pathlib import Path
import random
import re
import subprocess
import tokenize

from jsonschema import Draft202012Validator

from packages.programming.assignments import JsonAssignmentCatalog
from packages.programming.docker_sandbox import DockerSandbox
from .teaching_families import FAMILIES

KINDS = ("syntax", "logic", "boundary", "runtime")
QUICK_URL = "https://github.com/jkoppel/QuixBugs"
WRAP = "import json\nx=json.loads(input())\nresult = {expression}\nprint(json.dumps(result, ensure_ascii=False, sort_keys=True))\n"
INPUT = "标准输入是一行 JSON。按题面约定读取其值。"
OUTPUT = "输出一行 JSON，表示计算结果。"
TOPICS = {
    "arithmetic": "整数运算与取模", "aggregation": "序列统计及聚合",
    "comparison": "比较及区间边界", "boolean": "布尔和条件约定",
    "sequences": "下标、切片与顺序", "sets": "集合运算",
    "iteration": "遍历、计数或查找", "mappings": "字典及缺省值",
    "strings": "字符串操作", "nested": "嵌套序列", "functional": "映射与过滤",
    "exceptions": "异常与输入边界", "ordering": "排序及平局规则",
    "types": "类型转换", "recursion": "递归与终止",
    "dynamic-programming": "动态规划", "search": "搜索",
    "syntax": "Python 语法和定界符",
}
# Formal-study material is kept in the local research archive.
QUIX = {}
MUTATION_NOTES = {
    "syntax": "结果表达式附近的定界或语法被破坏，解释器在执行计算前拒绝解析。",
    "logic": "计算、比较或运算过程违反题意，典型输入下输出与预期不同。",
    "boundary": "边界的守卫或范围发生偏移，最小/最大/空值等特例被遗漏或错误包含。",
    "runtime": "程序在特定合法输入执行时触发运行异常，需要区分输入约束与程序自身错误。",
}


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def jsonl(path, rows):
    path.write_text("".join(dump(row) + "\n" for row in rows), encoding="utf-8")


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def tests_from(pairs):
    return [{"id": f"p{i+1}", "stdin": dump(x) + "\n", "stdout": dump(y) + "\n"}
            for i, (x, y) in enumerate(pairs)]


def authored():
    syntaxes = ("({})[", "({}]", "({}) :", "({}) +", "({}) ))", "({}) if", "({}) =", "({}) , ,")
    for index, (key, statement, topic, difficulty, ref, logic, edge, runtime, cases) in enumerate(FAMILIES):
        expressions = (syntaxes[index % len(syntaxes)].format(ref), logic, edge, runtime)
        for kind, wrong in zip(KINDS, expressions, strict=True):
            number = 3
            source = WRAP.format(expression=wrong)
            try:
                ast.parse(source)
            except SyntaxError as exc:
                if kind == "syntax":
                    number = exc.lineno or number
            yield {
                "id": f"s-{index+1:02d}-{kind}", "family": key, "title": statement,
                "statement": statement, "input_spec": INPUT, "output_spec": OUTPUT,
                "source": source, "reference": WRAP.format(expression=ref), "cases": tests_from(cases),
                "difficulty": difficulty, "kind": kind, "lines": [number],
                "knowledge": ["syntax" if kind == "syntax" else topic],
                "root_cause": f"{MUTATION_NOTES[kind]} 第 3 行使用 {wrong!r}，约定行为对应 {ref!r}。",
                "review": "draft_unreviewed",
                "provenance": {"kind": "constructed_assisted", "origin": "AI_EDU05 stage10 教学任务",
                               "original_id": key + "/" + kind,
                               "revision": "teaching_families-v1", "license": "project_internal_pending_release",
                               "adaptation": "Codex 辅助编写；题目与手列预期独立于错版；待本人初标与人工审核。"},
            }


def prune_documentation(source):
    # Preserve line numbers for upstream identifiers while removing examples and comments.
    lines = source.splitlines(keepends=True)
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            row, col = token.start
            lines[row-1] = lines[row-1][:col] + "\n"
    for node in ast.walk(ast.parse(source)):
        body = getattr(node, "body", ())
        if not isinstance(body, list) or not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            for row in range(first.lineno - 1, first.end_lineno):
                # The module docstring is absent from the benchmark computations.
                lines[row] = (" " * first.col_offset + "pass\n") if row == first.lineno-1 and not isinstance(node, ast.Module) else "\n"
    # Some upstream prose is a standalone string at the bottom, not a docstring.
    for stmt in ast.parse(source).body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            for row in range(stmt.lineno-1, stmt.end_lineno):
                lines[row] = "\n"
    return "".join(lines).rstrip() + "\n"


def public_corpus(root):
    revision = subprocess.check_output(["/Library/Developer/CommandLineTools/usr/bin/git", "-C", str(root),
                                        "rev-parse", "HEAD"], text=True).strip()
    if "Permission is hereby granted" not in (root / "LICENSE").read_text():
        raise ValueError("QuixBugs MIT 许可证未核对")
    for key, (description, topic) in QUIX.items():
        bad_path, ok_path = f"python_programs/{key}.py", f"correct_python_programs/{key}.py"
        case_path = f"json_testcases/{key}.json"
        try:
            raw = (root / bad_path).read_text()
            good = (root / ok_path).read_text()
            bad, correct = prune_documentation(raw), prune_documentation(good)
            test_rows = read_rows(root / case_path)
            bounded = [(a, expected) for a, expected in test_rows
                       if isinstance(a, list) and len(dump(a)) <= 500 and len(dump(expected)) <= 1500]
            if len(bounded) < 2:
                continue
            # Keep up to four distinct inputs, sampled across the published cases.
            select = [bounded[i] for i in sorted({0, min(1, len(bounded)-1), len(bounded)//2, len(bounded)-1})]
            select = list({dump(args): (args, expected) for args, expected in select}.values())
            if len(select) < 2:
                continue
            wrapper = ("\nimport json as _stage10_json\n"
                       f"_stage10_result = {key}(*_stage10_json.loads(input()))\n"
                       "if hasattr(_stage10_result, '__next__'):\n"
                       "    _stage10_result = list(_stage10_result)\n"
                       "print(_stage10_json.dumps(_stage10_result, ensure_ascii=False, sort_keys=True))\n")
            left, right = bad.splitlines(), correct.splitlines()
            # Upstream correct files may differ in whitespace; require a nonblank code change.
            changed = [(a0+1, left[a0:a1], right[b0:b1])
                       for tag, a0, a1, b0, b1 in SequenceMatcher(a=[s.rstrip() for s in left],
                                                                  b=[s.rstrip() for s in right],
                                                                  autojunk=False).get_opcodes()
                       if tag == "replace" and " ".join(left[a0:a1]).strip() and " ".join(right[b0:b1]).strip()]
            line, before, after = changed[0]
        except (FileNotFoundError, ValueError, SyntaxError, StopIteration, IndexError, tokenize.TokenError):
            continue
        yield {
            "id": f"q-{key.replace('_','-')}", "family": f"quixbugs-{key}", "title": description,
            "statement": description, "input_spec": "输入一行 JSON 参数数组，按源任务参数顺序。",
            "output_spec": OUTPUT, "source": bad+wrapper, "reference": correct+wrapper,
            "cases": tests_from(select), "difficulty": "advanced" if topic in {"recursion", "dynamic-programming"}
            else "intermediate", "kind": "logic", "lines": [line], "knowledge": [topic],
            "root_cause": f"按公开参考差异待核：第 {line} 行 {(' '.join(before)).strip()!r} 与参考 "
                          f"{(' '.join(after)).strip()!r} 不同；候选根因和定位由人复查。",
            "review": "draft_unreviewed",
            "provenance": {"kind": "public_benchmark", "origin": QUICK_URL, "original_id": key,
                           "revision": revision, "license": "MIT",
                           "adaptation": "清除注释及说明字符串，正文行号保留。追加 JSON I/O 包装；从公开测试选最多四个。"
                           "输出 JSON 键排序，生成器取列表。未更改算法。",
                           "code_path": bad_path, "reference_path": ok_path, "test_path": case_path,
                           "source_sha256": sha_bytes(raw.encode())},
        }


class Canonical(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id not in {"input", "json", "print", "result", "x", "len", "sum", "abs", "min", "max"}:
            node.id = "_symbol"
        return node

    def visit_arg(self, node):
        node.arg = "_symbol"
        return node


def signature(source):
    try:
        return ast.dump(Canonical().visit(ast.parse(source)), include_attributes=False)
    except SyntaxError:
        # Syntax failures are still compared after whitespace and identifier normalization.
        compact = re.sub(r"\s+","",source)
        return re.sub(r"\b[A-Za-z_][A-Za-z_0-9]*\b", "_symbol", compact)


def schema():
    return json.loads(Path(__file__).with_name("candidate.schema.json").read_text())


def static_issues(rows, dev_sources):
    validator = Draft202012Validator(schema())
    seen = {signature(x): "development" for x in dev_sources}
    failures, near = {}, []
    near_cache = {kind: [] for kind in KINDS}
    for item in rows:
        ident = item["id"]
        errors = sorted(validator.iter_errors(item), key=lambda x: str(x.path))
        ast_code = signature(item["source"])
        if errors:
            failures[ident] = "schema_invalid"
        elif ast_code in seen:
            failures[ident] = f"exact_normalized_duplicate:{seen[ast_code]}"
        else:
            seen[ast_code] = ident
            if item["provenance"]["kind"] == "constructed_assisted":
                # Compare the changed expression without its shared JSON transport.
                part = item["source"].splitlines()[2]
                for old in near_cache[item["kind"]]:
                    ratio = SequenceMatcher(None, re.sub(r"\s", "", part), old[2], autojunk=False).ratio()
                    if ratio >= .96 and item["family"] != old[1]:
                        near.append({"left": old[0], "right": ident, "similarity": round(ratio, 3),
                                     "status": "human_near_duplicate_review"})
                near_cache[item["kind"]].append((ident, item["family"], re.sub(r"\s", "", part)))
    return failures, near


def execute_checks(rows, failures):
    sandbox = DockerSandbox.from_environment()
    sandbox.run("print('stage10-qa')\n")
    refjobs = {}
    for row in rows:
        if row["id"] in failures:
            continue
        for case in row["cases"]:
            refjobs.setdefault((row["reference"], case["stdin"]), case["stdout"])

    def run_ref(key):
        code, value = key
        result = sandbox.run(code, value)
        return key, (result.status, result.stdout == refjobs[key])

    with ThreadPoolExecutor(max_workers=2) as threads:
        refs = dict(threads.map(run_ref, refjobs))
        def run_candidate(row):
            if row["id"] in failures:
                return {"id":row["id"], "status": "excluded", "reason":failures[row["id"]]}
            cases, statuses, expected = row["cases"], [], []
            shared_ok = True
            for case in cases:
                good = refs[(row["reference"], case["stdin"])]
                shared_ok &= good == ("ok", True) and refjobs[(row["reference"],case["stdin"])] == case["stdout"]
                bad = sandbox.run(row["source"], case["stdin"])
                statuses.append(bad.status if bad.status != "ok"
                                else "passed" if bad.stdout == case["stdout"] else "assertion_failed")
                expected.append(good[0])
            reason = None
            if not shared_ok:
                reason = "reference_does_not_match_contract"
            elif any(s in {"timeout","memory_limit","output_limit"} for s in statuses):
                reason = "resource_status_not_a_scored_fault"
            elif not any(s != "passed" for s in statuses):
                reason = "fault_not_observed"
            elif row["provenance"]["kind"] == "constructed_assisted" and (
                (row["kind"] == "syntax" and "syntax_error" not in statuses)
                or (row["kind"] == "runtime" and "runtime_error" not in statuses)
                or (row["kind"] in {"logic","boundary"} and "assertion_failed" not in statuses)
            ):
                reason = "fault_kind_not_observed"
            return {"id":row["id"], "status":"excluded" if reason else "mechanical_pass",
                    "reason":reason, "reference_runtime":expected, "wrong_tests":statuses,
                    "case_ids":[case["id"] for case in cases]}
        return list(threads.map(run_candidate, rows))


def export_reviews(out, rows, checks, near):
    passed = {x["id"] for x in checks if x["status"] == "mechanical_pass"}
    by_id = {r["id"]: r for r in rows}
    check_map = {x["id"]: x for x in checks}
    strata = {}
    for row in rows:
        if row["id"] in passed:
            strata.setdefault((row["kind"],row["difficulty"]), []).append(row)
    rng = random.Random(20261217)
    for bucket in strata.values():
        rng.shuffle(bucket)
    selected, families = [], set()
    for _ in range(40):
        for key in sorted(strata):
            pending = next((r for r in strata[key] if r["family"] not in families), None)
            if pending:
                selected.append(pending)
                families.add(pending["family"])
            if len(selected) >= 40:
                break
        if len(selected) >= 40:
            break
    if len(selected) != 40:
        raise ValueError("不足 40 个独立题族供导师复核")
    near_ids = {row["right"] for row in near}
    fields = ("id","family","origin","difficulty","kind_draft","lines_draft","knowledge_draft","root_cause_draft",
              "quality","similarity_review","review_status","reviewer_id","reviewed_at","kind_final","lines_final",
              "knowledge_final","root_cause_final","dispute","similarity_decision","evidence","source","reference","hidden_cases")
    for name, ids in (("人工初标工作表.csv", list(by_id)), ("导师独立复核40例.csv",[x["id"] for x in selected])):
        with (out / name).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for ident in ids:
                row = by_id[ident]
                treatment = "draft_unreviewed" if ident in passed else "mechanical_excluded"
                writer.writerow({"id":ident,"family":row["family"],"origin":row["provenance"]["kind"],
                                 "difficulty":row["difficulty"],"kind_draft":row["kind"],"lines_draft":dump(row["lines"]),
                                 "knowledge_draft":dump(row["knowledge"]),"root_cause_draft":row["root_cause"],
                                 "quality":check_map[ident]["status"],"review_status":treatment,
                                 "similarity_review": "review" if ident in near_ids else "",
                                 "source":row["source"],"reference":row["reference"],"hidden_cases":dump(row["cases"])})
    mentor_ids = {row["id"]: f"M{index:02d}" for index,row in enumerate(selected,1)}
    with (out/"受控_导师编号映射.csv").open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("mentor_id","candidate_id"))
        writer.writerows((mentor_ids[item["id"]],item["id"]) for item in selected)
    chapters = ["# 导师独立复核 · 40 个不同题族", "未附初标根因、分类和行号，先独立填写。每例给出错码、参考和用例证据。"]
    for row in selected:
        ident = row["id"]
        chapters.append(f"## {mentor_ids[ident]} · {row['difficulty']}\n\n{row['statement']}\n\n"
                        f"来源：{row['provenance']['kind']}\n\n"
                        f"错码\n\n```python\n{row['source']}```\n\n"
                        f"参考\n\n```python\n{row['reference']}```\n\n"
                        f"证据：{dump(row['cases'])}；错版判定 {dump(check_map[ident]['wrong_tests'])}。\n\n"
                        "请填写类别、根因、行号、知识点、是否接受和争议说明。\n")
    (out/"导师独立复核40例.md").write_text("\n\n".join(chapters), encoding="utf-8")
    # Suppress first-rater draft labels in the separate mentor sheet.
    mentor_path = out/"导师独立复核40例.csv"
    with mentor_path.open(encoding="utf-8-sig",newline="") as stream:
        mentor_rows = list(csv.DictReader(stream))
    mentor_fields = [k for k in fields if not k.endswith("_draft") and k not in {"family","similarity_review"}]
    with mentor_path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=mentor_fields,extrasaction="ignore")
        writer.writeheader()
        writer.writerows({**row,"id":mentor_ids[row["id"]]} for row in mentor_rows)
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    rows = [*authored(), *public_corpus(args.public)]
    if len(rows) < 220 or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("候选数或编号唯一性不满足")
    (out/"QuixBugs-MIT-LICENSE.txt").write_bytes((args.public/"LICENSE").read_bytes())
    dev = [r["incorrect"] for p in JsonAssignmentCatalog().directory.glob("*.json")
           if "incorrect" in (r:=json.loads(p.read_text()))]
    failures, near = static_issues(rows, dev)
    draft = out/"候选草案.jsonl"
    jsonl(draft, rows)
    print(f"{len(rows)} candidates; Docker test start", flush=True)
    checks = execute_checks(rows, failures)
    status = {x["id"]:x for x in checks}
    for row in rows:
        if row["provenance"]["kind"]=="public_benchmark" and status[row["id"]]["status"]=="mechanical_pass":
            if "runtime_error" in status[row["id"]]["wrong_tests"]:
                row["kind"]="runtime"
    jsonl(draft, rows)
    quality = out/"quality.json"
    quality.write_text(json.dumps(checks,ensure_ascii=False,indent=2)+"\n")
    jsonl(out/"near_duplicates.jsonl",near)
    selected = export_reviews(out, rows, checks, near)
    with (out/"来源清单.csv").open("w",encoding="utf-8-sig",newline="") as file:
        fields = ("id","family","kind","origin","original_id","revision","license","adaptation",
                  "code_path","reference_path","test_path","source_sha256")
        writer = csv.DictWriter(file,fieldnames=fields)
        writer.writeheader()
        for r in rows: writer.writerow({"id":r["id"],"family":r["family"],**r["provenance"]})
    qualified = [r for r in rows if status[r["id"]]["status"]=="mechanical_pass"]
    summary = {
        "candidate_count":len(rows), "mechanical_pass":len(qualified), "human_accepted":0,
        "candidates_by_origin":Counter(r["provenance"]["kind"] for r in rows),
        "qualified_by_origin":Counter(r["provenance"]["kind"] for r in qualified),
        "qualified_by_category":Counter(r["kind"] for r in qualified),
        "qualified_by_difficulty":Counter(r["difficulty"] for r in qualified),
        "accepted_families":len({r["family"] for r in qualified}),
        "excluded_reasons":Counter((info["reason"] or "").split(":")[0] for info in checks if info["reason"]),
        "review_strata":Counter(r["kind"]+" / "+r["difficulty"] for r in selected),
        "near_duplicate_pairs_pending":len(near), "sha256":sha_bytes(draft.read_bytes()),
        "quality_sha256":sha_bytes(quality.read_bytes()),
        "near_duplicates_sha256":sha_bytes((out/"near_duplicates.jsonl").read_bytes()),
    }
    (out/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
