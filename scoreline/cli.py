"""score-line-audit 的命令行入口。

三个子命令：
  scan <path>...     扫文件/目录，有发现 exit 1，无发现 exit 0，路径不存在 exit 2
  selftest           每条规则「坏例必报 + 好例不报」，全过 exit 0
  prove-red          注入变异 -> 断言必须变红；若某变异没能变红，说明该断言是装饰，
                     自己 exit 1 并点名
"""
from __future__ import annotations

import argparse
import json
import sys
import textwrap
from pathlib import Path
from typing import List, Tuple

from .rules import Finding, analyze_file, analyze_source

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


# --------------------------------------------------------------- 语料/夹具

FIXTURES = {
    "A_bad": '''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=0.0, info={"error": str(e)})

        def display(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
    ''',
    "A_good": '''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=None, info={"error": str(e)})

        def display(results):
            ok = [r for r in results if r.info.get("error") is None]
            rewards = [r.reward for r in ok]
            return sum(rewards) / len(rewards)
    ''',
    "A_no_error_field": '''
        def display(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
    ''',
    "B_bad": '''
        from math import comb
        def display(results):
            num_trials = len(set([r.trial for r in results]))
            c_per = {}
            for r in results:
                c_per[r.task_id] = c_per.get(r.task_id, 0) + (1 if r.reward >= 1 else 0)
            out = {}
            for k in range(1, num_trials + 1):
                s = 0
                for c in c_per.values():
                    s += comb(c, k) / comb(num_trials, k)
                out[k] = s / len(c_per)
            return out
    ''',
    "C_bad_return": '''
        def __call__(self, message_list):
            while True:
                try:
                    resp = self.client.chat.completions.create(model=self.model)
                    return SamplerResponse(response_text=resp.choices[0].message.content)
                except BadRequestError as e:
                    return SamplerResponse(response_text="No response (bad request).")
    ''',
    "C_good": '''
        def __call__(self, message_list):
            while True:
                try:
                    resp = self.client.chat.completions.create(model=self.model)
                    return SamplerResponse(response_text=resp.choices[0].message.content)
                except BadRequestError as e:
                    return SamplerResponse(response_text=None, error={"type": "BadRequestError"})
    ''',
    "C_ingestion_not_scoring": '''
        def ingest_directory_contents(root_dir):
            files_content = {}
            for rel in list_files(root_dir):
                filename = os.path.join(root_dir, rel)
                encoding = detect_encoding(filename)
                if encoding is None:
                    content = "[BINARY DATA FILE]"
                else:
                    try:
                        with open(filename, encoding=encoding) as fh:
                            content = fh.read()
                    except (UnicodeDecodeError, LookupError):
                        content = "[BINARY DATA FILE]"
                files_content[rel] = content
            return files_content
    ''',
    "B_good": '''
        from math import comb
        def display(results):
            per_task = {}
            for r in results:
                per_task.setdefault(r.task_id, []).append(r.reward)
            out = {}
            for k in range(1, 5):
                vals = []
                for rs in per_task.values():
                    n = len(rs)
                    c = sum(1 for x in rs if x >= 1 - 1e-6)
                    vals.append(comb(c, k) / comb(n, k) if n >= k else None)
                scored = [v for v in vals if v is not None]
                out[k] = sum(scored) / len(scored) if scored else None
            return out
    ''',
}

CASES: List[Tuple[str, str, str, bool]] = [
    # (规则, 夹具名, 说明, 应报?)
    ("ERROR_FOLDED_INTO_SCORE", "A_bad", "记录 error 但算分只读 reward", True),
    ("ERROR_FOLDED_INTO_SCORE", "A_good", "算分前过滤 error/None", False),
    ("ERROR_FOLDED_INTO_SCORE", "A_no_error_field", "库里根本没记 error -> 不适用", False),
    ("DENOMINATOR_DRIFT", "B_bad", "全局 max trial 当每任务分母", True),
    ("DENOMINATOR_DRIFT", "B_good", "每任务自己的 n_i，n_i<k 记不可算", False),
    ("ERROR_TEXT_AS_OUTPUT", "C_bad_return", "except 里把错误文案当 response_text", True),
    ("ERROR_TEXT_AS_OUTPUT", "C_good", "错误单列 error 字段", False),
    ("ERROR_TEXT_AS_OUTPUT", "C_ingestion_not_scoring", "读文件占位文案，与评分无关", False),
]


def _src(key: str) -> str:
    return textwrap.dedent(FIXTURES[key])


def _has(src: str, rule: str) -> bool:
    return any(f.rule == rule for f in analyze_source(src, "fixture.py"))


# ------------------------------------------------------------------ 三个命令

def cmd_scan(paths: List[str], as_json: bool) -> int:
    targets: List[Path] = []
    for p in paths:
        pp = Path(p)
        if not pp.exists():
            print(f"MISSING_PATH: {p}", file=sys.stderr)
            return EXIT_USAGE
        if pp.is_dir():
            targets.extend(sorted(x for x in pp.rglob("*.py") if x.is_file()))
        else:
            targets.append(pp)

    findings: List[Finding] = []
    for t in targets:
        try:
            findings.extend(analyze_file(str(t)))
        except SyntaxError as e:
            print(f"SYNTAX_ERROR: {t}: {e}", file=sys.stderr)

    if as_json:
        print(json.dumps({"scanned": [str(t) for t in targets],
                          "findings": [f.as_dict() for f in findings]}, ensure_ascii=False, indent=1))
    else:
        for f in findings:
            print(f"{f.rule}\t{f.path}:{f.line}\t{f.message}")
            for e in f.evidence:
                print(f"    {e}")
        if not findings:
            print(f"NO_FINDINGS ({len(targets)} file(s) scanned)")
        else:
            print(f"\n{len(findings)} finding(s) in {len(targets)} file(s)")
    return EXIT_FINDINGS if findings else EXIT_CLEAN


def cmd_selftest() -> int:
    failures = []
    for rule, key, why, should in CASES:
        got = _has(_src(key), rule)
        ok = got == should
        mark = "PASS" if ok else "FAIL"
        print(f"{mark}\t{rule}\t{key}\t{why}\texpected={'hit' if should else 'silent'}\tgot={'hit' if got else 'silent'}")
        if not ok:
            failures.append((rule, key))
    if failures:
        print(f"\nSELFTEST FAILED: {failures}", file=sys.stderr)
        return EXIT_FINDINGS
    print(f"\nSELFTEST PASS ({len(CASES)} cases)")
    return EXIT_CLEAN


# 变异：把某条规则关掉，看对应断言是否会变红。
MUTATIONS = {
    "disable_rule_A": ("ERROR_FOLDED_INTO_SCORE", "A_bad"),
    "disable_rule_B": ("DENOMINATOR_DRIFT", "B_bad"),
    "disable_rule_C": ("ERROR_TEXT_AS_OUTPUT", "C_bad_return"),
}




def cmd_prove_red() -> int:
    """每个变异必须让「应报的那条断言」真的变红；否则该断言是装饰。"""
    import importlib
    import scoreline.rules as original

    survivors = []
    for name, (rule, fixture) in MUTATIONS.items():
        mod = importlib.reload(original)
        if name == "disable_rule_A":
            mod._error_dict_sites = lambda tree: []
        elif name == "disable_rule_B":
            mod._global_denominator = lambda tree: None
        else:  # disable_rule_C
            mod.rule_c_error_text_as_output = lambda tree, path: []
        # 在这个被削弱的环境里，坏例还报得出来吗？
        still_reports = any(f.rule == rule for f in mod.analyze_source(_src(fixture), "fixture.py"))
        turned_red = not still_reports
        print(f"MUTATION {name}: target_rule={rule} turned_red={turned_red}")
        if not turned_red:
            survivors.append(name)

    importlib.reload(original)  # 复原，避免污染同进程后续断言

    if survivors:
        print(f"\nPROVE-RED FAILED: 这些变异没能让断言变红（断言是装饰）: {survivors}", file=sys.stderr)
        return EXIT_FINDINGS
    print("\nPROVE-RED PASS: 所有变异都让对应断言变红")
    return EXIT_CLEAN


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scoreline", description="score-line-audit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="扫描 Python 源文件/目录")
    p_scan.add_argument("paths", nargs="+")
    p_scan.add_argument("--json", action="store_true")

    sub.add_parser("selftest", help="每条规则坏例必报 + 好例不报")
    sub.add_parser("prove-red", help="变异测试：断言必须会红")

    args = ap.parse_args(argv)
    if args.cmd == "scan":
        return cmd_scan(args.paths, args.json)
    if args.cmd == "selftest":
        return cmd_selftest()
    if args.cmd == "prove-red":
        return cmd_prove_red()
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
