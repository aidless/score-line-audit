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

from . import __version__
from .rules import RULE_IDS, Finding, analyze_source
from .sarif import to_sarif
from .suppress import (
    code_lines,
    common_base,
    fingerprint,
    inline_ignores,
    load_baseline,
    relpath_uri,
    write_baseline,
)

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2
# 有文件解析不了 = 这次扫描没覆盖它声称覆盖的范围。必须与「干净」区分开：
# 否则挂进 CI 时，它会对着一个读不动的仓库报 exit 0（AUDIT-2026-11-12 §2 D3）。
EXIT_INCOMPLETE = 3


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
    "A_cross_function_guard": '''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=0.0, info={"error": str(e)})

        def bad(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)

        def good(results):
            rewards = [r.reward for r in results if r.info.get("error") is None]
            return sum(rewards) / len(rewards)
    ''',
    "A_append_guard": '''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=0.0, info={"error": str(e)})

        def display(results):
            rewards = []
            for r in results:
                if r.info.get("error"):
                    continue
                rewards.append(r.reward)
            return sum(rewards) / len(rewards)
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
    "D_bad": '''
        import numpy as np
        def aggregate(results):
            try:
                scores = [model.score(r) for r in results]
            except Exception as e:
                print(e)
                scores = [np.NAN]
            return {"bleurt": np.mean(scores)}
    ''',
    "D_good": '''
        import numpy as np
        def aggregate(results):
            scores = [model.score(r) for r in results if r.error is None]
            return {"bleurt": np.mean(scores)}
    ''',
}

CASES: List[Tuple[str, str, str, bool]] = [
    # (规则, 夹具名, 说明, 应报?)
    ("ERROR_FOLDED_INTO_SCORE", "A_bad", "记录 error 但算分只读 reward", True),
    ("ERROR_FOLDED_INTO_SCORE", "A_good", "算分前过滤 error/None", False),
    ("ERROR_FOLDED_INTO_SCORE", "A_no_error_field", "库里根本没记 error -> 不适用", False),
    ("ERROR_FOLDED_INTO_SCORE", "A_cross_function_guard", "兄弟函数同名变量的守卫不能借用 -> 该报", True),
    ("ERROR_FOLDED_INTO_SCORE", "A_append_guard", "条件 append 已是过滤 -> 不报", False),
    ("DENOMINATOR_DRIFT", "B_bad", "全局 max trial 当每任务分母", True),
    ("DENOMINATOR_DRIFT", "B_good", "每任务自己的 n_i，n_i<k 记不可算", False),
    ("ERROR_TEXT_AS_OUTPUT", "C_bad_return", "except 里把错误文案当 response_text", True),
    ("ERROR_TEXT_AS_OUTPUT", "C_good", "错误单列 error 字段", False),
    ("ERROR_TEXT_AS_OUTPUT", "C_ingestion_not_scoring", "读文件占位文案，与评分无关", False),
    ("DATAFRAME_ERROR_FOLDED", "D_bad", "except 里塞 NaN 占位值再求均值", True),
    ("DATAFRAME_ERROR_FOLDED", "D_good", "推导式里按 error 过滤后再求均值", False),
]


def _src(key: str) -> str:
    return textwrap.dedent(FIXTURES[key])


def _has(src: str, rule: str) -> bool:
    return any(f.rule == rule for f in analyze_source(src, "fixture.py"))


# ------------------------------------------------------------------ 三个命令

def _collect_targets(paths: List[str]):
    """返回 (targets, base)；路径不存在时返回 (None, None)。"""
    targets: List[Path] = []
    for p in paths:
        pp = Path(p)
        if not pp.exists():
            print(f"MISSING_PATH: {p}", file=sys.stderr)
            return None, None
        if pp.is_dir():
            targets.extend(sorted(x for x in pp.rglob("*.py") if x.is_file()))
        else:
            targets.append(pp)
    return targets, common_base(targets)


def _entry(finding: Finding, fp: str) -> dict:
    return {"rule": finding.rule, "path": finding.path, "line": finding.line, "fingerprint": fp}


def cmd_scan(paths: List[str], fmt: str = "text",
             baseline: str = None, write_to: str = None,
             allow_empty: bool = False) -> int:
    if baseline and write_to:
        print("USAGE: --baseline 与 --write-baseline 不能同时用", file=sys.stderr)
        return EXIT_USAGE

    targets, base = _collect_targets(paths)
    if targets is None:
        return EXIT_USAGE

    findings: List[Finding] = []
    parsed: List[str] = []
    unparsed: List[str] = []
    lines_by_uri: dict = {}
    suppressed_inline: List[dict] = []

    for t in targets:
        uri = relpath_uri(t, base) if base else t.name
        try:
            source = Path(t).read_text(encoding="utf-8", errors="ignore")
            found = analyze_source(source, uri)
        except SyntaxError as e:
            # 解析不了 = 这个文件没被分析过。它既不能算进「扫过」，也不能被静默丢掉。
            print(f"SYNTAX_ERROR: {t}: {e}", file=sys.stderr)
            unparsed.append(uri)
            continue
        parsed.append(uri)
        lines = code_lines(source)
        lines_by_uri[uri] = lines
        ignores, unknown = inline_ignores(source)
        for line_no, name in unknown:
            print(f"UNKNOWN_RULE: {uri}:{line_no} {name!r} "
                  f"(known: {', '.join(RULE_IDS)})", file=sys.stderr)
        for f in found:
            if f.rule in ignores.get(f.line, ()):
                suppressed_inline.append(
                    _entry(f, fingerprint(f.rule, f.path, f.line, lines)))
            else:
                findings.append(f)

    paired = [(f, fingerprint(f.rule, f.path, f.line, lines_by_uri[f.path]))
              for f in findings]

    if write_to:
        write_baseline(write_to, [_entry(f, fp) for f, fp in paired])
        print(f"BASELINE_WRITTEN: {len(paired)} finding(s) -> {write_to}")
        if unparsed:
            print(f"\nINCOMPLETE: {len(unparsed)} of {len(targets)} file(s) could not be "
                  f"parsed; 这份 baseline 不含它们，不能当完整的存量基线", file=sys.stderr)
            return EXIT_INCOMPLETE
        return EXIT_CLEAN

    suppressed_baseline: List[dict] = []
    if baseline:
        try:
            known = load_baseline(baseline)
        except (OSError, ValueError, KeyError) as e:
            print(f"BAD_BASELINE: {baseline}: {e}", file=sys.stderr)
            return EXIT_USAGE
        remaining = []
        for f, fp in paired:
            if known[fp] > 0:
                known[fp] -= 1
                suppressed_baseline.append(_entry(f, fp))
            else:
                remaining.append((f, fp))
        paired = remaining

    if fmt == "sarif":
        print(json.dumps(to_sarif(paired, __version__), ensure_ascii=False, indent=1))
    elif fmt == "json":
        print(json.dumps({"targets": [str(t) for t in targets],
                          "parsed": parsed,
                          "unparsed": unparsed,
                          "findings": [f.as_dict() for f, _ in paired],
                          "suppressed_inline": suppressed_inline,
                          "suppressed_baseline": suppressed_baseline},
                         ensure_ascii=False, indent=1))
    else:
        for f, _ in paired:
            print(f"{f.rule}\t{f.path}:{f.line}\t{f.message}")
            for e in f.evidence:
                print(f"    {e}")
        if not paired and not unparsed:
            if suppressed_inline or suppressed_baseline:
                print(f"NO_NEW_FINDINGS ({len(parsed)} file(s) parsed)")
            else:
                print(f"NO_FINDINGS ({len(parsed)} file(s) parsed)")
        elif not paired:
            print(f"CLEAN_AMONG_PARSED ({len(parsed)} file(s) parsed)")
        else:
            print(f"\n{len(paired)} finding(s) in {len(parsed)} file(s) parsed")
        # 抑制过多少必须打出来：静默吞掉正是本工具在审计里抓的那类毛病。
        if suppressed_inline:
            print(f"{len(suppressed_inline)} suppressed by inline comment")
        if suppressed_baseline:
            print(f"{len(suppressed_baseline)} suppressed by baseline")
        if unparsed:
            print(f"\nINCOMPLETE: {len(unparsed)} of {len(targets)} file(s) could not be parsed "
                  f"and were NOT analyzed -> results are partial")

    # 空语料 ≠ 干净：目录指错、只含非 .py、被 .gitignore 式过滤掏空时，
    # 「NO_FINDINGS (0 file(s) parsed)」会让 CI 变绿，而本工具存在的理由正是
    # 抓「看起来干净其实是没测」。按自身语义，没分析的语料是 INCOMPLETE。
    if not parsed and not unparsed and not allow_empty:
        print(f"EMPTY_CORPUS: {len(targets)} 个目标里没有任何可分析的 Python 文件 -> "
              f"拒绝把空语料判成干净（确实没有可审的东西时加 --allow-empty）",
              file=sys.stderr)
        return EXIT_INCOMPLETE

    if unparsed:
        return EXIT_INCOMPLETE
    return EXIT_FINDINGS if paired else EXIT_CLEAN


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
    "disable_rule_D": ("DATAFRAME_ERROR_FOLDED", "D_bad"),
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
        elif name == "disable_rule_C":
            mod.rule_c_error_text_as_output = lambda tree, path: []
        elif name == "disable_rule_D":
            mod.rule_d_dataframe_error_folded = lambda tree, path: []
        else:  # 新加变异却忘了写对应削弱手段时，必须炸出来而不是静默走 C 的分支
            raise SystemExit(f"unknown mutation: {name}")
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
    # 装成命令行之后第一件事就是问版本：`scoreline --version` 必须能答，
    # 否则只能靠 `pip show` 反推，CI 里也没法把版本写进 SARIF 之外的日志。
    ap.add_argument("--version", action="version", version=f"scoreline {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="扫描 Python 源文件/目录")
    p_scan.add_argument("paths", nargs="+")
    p_scan.add_argument("--format", choices=("text", "json", "sarif"), default="text")
    p_scan.add_argument("--json", action="store_true", help="--format json 的旧写法")
    p_scan.add_argument("--baseline", default=None,
                        help="已知发现的指纹清单；命中的不再报，只计数")
    p_scan.add_argument("--write-baseline", default=None, metavar="PATH",
                        help="把当前发现写成 baseline（存量冻结用）")
    p_scan.add_argument("--allow-empty", action="store_true",
                        help="空语料也判干净（默认判 INCOMPLETE，防止「目录指错 → CI 变绿」）")

    sub.add_parser("selftest", help="每条规则坏例必报 + 好例不报")
    sub.add_parser("prove-red", help="变异测试：断言必须会红")

    args = ap.parse_args(argv)
    if args.cmd == "scan":
        fmt = "json" if args.json else args.format
        return cmd_scan(args.paths, fmt, args.baseline, args.write_baseline,
                        args.allow_empty)
    if args.cmd == "selftest":
        return cmd_selftest()
    if args.cmd == "prove-red":
        return cmd_prove_red()
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
