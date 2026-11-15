"""把 semgrep 与 scoreline 放在同一批文件上对比：谁能报、谁报多了。

对照的是同一个意图（"错误被折进分数"），所以两者的命中集合可以直接比。
结论只对这批语料与这条 semgrep 规则成立，不要外推成"semgrep 不行"。

用法::

    python3 experiments/semgrep_comparison.py                    # 语料默认 ~/eval-audit-corpus
    python3 experiments/semgrep_comparison.py --corpus /path/to/corpus
    python3 experiments/semgrep_comparison.py --semgrep-json snap.json   # 用已存快照，不重跑 semgrep
    python3 experiments/semgrep_comparison.py --semgrep-bin /tmp/venv-sg/bin/semgrep

semgrep 不是本项目的依赖。没有 semgrep 也没有快照时，脚本只报 scoreline 那一半。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import warnings
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULES = HERE / "semgrep-comparison" / "best.yml"
DEFAULT_CORPUS = Path.home() / "eval-audit-corpus"

# semgrep 的 rule id -> scoreline 的 rule id
RULE_MAP = {
    "a-best": "ERROR_FOLDED_INTO_SCORE",
    "c-best": "ERROR_TEXT_AS_OUTPUT",
    "d-best": "DATAFRAME_ERROR_FOLDED",
}


def _import_scoreline():
    sys.path.insert(0, str(HERE.parent))
    from scoreline.rules import analyze_file  # noqa: PLC0415

    return analyze_file


def scoreline_hits(corpus: Path) -> dict[str, set[tuple[str, int]]]:
    analyze_file = _import_scoreline()
    hits: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for path in sorted(corpus.rglob("*.py")):
        for finding in analyze_file(str(path)):
            hits[finding.rule].add((str(path), finding.line))
    return hits


def run_semgrep(corpus: Path, semgrep_bin: str) -> dict:
    proc = subprocess.run(
        [semgrep_bin, "--config", str(RULES), "--json", "--quiet", str(corpus)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        raise SystemExit(f"semgrep failed ({proc.returncode}): {proc.stderr[:400]}")
    return json.loads(proc.stdout)


def load_semgrep_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def semgrep_hits(payload: dict, corpus: Path) -> dict[str, set[tuple[str, int]]]:
    """接受两种形状：semgrep --json 原样输出，或本仓库存的精简快照。"""
    hits: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for result in payload.get("results", []):
        rule = result["check_id"].rsplit(".", 1)[-1]
        raw = Path(result["path"])
        abs_path = raw if raw.is_absolute() else (corpus / raw)
        line = result.get("line") or result["start"]["line"]
        hits[rule].add((str(abs_path), line))
    return hits


def _rel(path: str, corpus: Path) -> str:
    try:
        return str(Path(path).relative_to(corpus))
    except ValueError:
        return path


def report(
    corpus: Path,
    sl: dict[str, set[tuple[str, int]]],
    sg: dict[str, set[tuple[str, int]]] | None,
) -> int:
    print(f"corpus: {corpus}")
    print(f"scoreline rules: {', '.join(sorted(sl))}")
    print()

    if sg is None:
        print("semgrep: 未运行（没有 semgrep，也没有快照）")
        for rule in sorted(sl):
            print(f"  {rule:<24} {len(sl[rule]):>4}")
        return 0

    header = f"{'semgrep / scoreline':<38}{'semgrep':>9}{'scoreline':>11}{'both':>7}{'sg only':>9}{'sl only':>9}"
    print(header)
    print("-" * len(header))
    total_sg = 0
    total_both = 0
    for sg_rule, sl_rule in RULE_MAP.items():
        a, b = sg.get(sg_rule, set()), sl.get(sl_rule, set())
        both = a & b
        total_sg += len(a)
        total_both += len(both)
        print(
            f"{sg_rule + ' / ' + sl_rule:<38}{len(a):>9}{len(b):>11}"
            f"{len(both):>7}{len(a - b):>9}{len(b - a):>9}"
        )
    # 没有 semgrep 对照规则的 scoreline 规则，单独列出来，不能悄悄算进总数
    unpaired = [r for r in sorted(sl) if r not in RULE_MAP.values()]
    for rule in unpaired:
        b = sl[rule]
        print(f"{'(no semgrep rule) / ' + rule:<38}{'-':>9}{len(b):>11}{'-':>7}{'-':>9}{len(b):>9}")

    total_sl = sum(len(v) for v in sl.values())
    print("-" * len(header))
    print(f"{'total':<38}{total_sg:>9}{total_sl:>11}{total_both:>7}"
          f"{total_sg - total_both:>9}{total_sl - total_both:>9}")

    if total_sg:
        print()
        print(f"semgrep precision on this corpus: {total_both}/{total_sg} "
              f"({total_both / total_sg:.1%})")

    only_sl = set().union(*sl.values()) - set().union(*sg.values())
    if only_sl:
        print()
        print("scoreline 报了而 semgrep 没报（形态之外的东西）:")
        for path, line in sorted(only_sl):
            print(f"  {_rel(path, corpus)}:{line}")

    return 0


def main(argv: list[str] | None = None) -> int:
    # 语料里有大量 "\%" "\s" 这类旧式正则字面量，ast.parse 会逐条告警。
    # 告警与本次对照无关，压掉以免淹掉结论。
    warnings.simplefilter("ignore", SyntaxWarning)

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    ap.add_argument("--semgrep-json", type=Path, default=None,
                    help="已保存的 semgrep --json 输出，给了就不重跑")
    ap.add_argument("--semgrep-bin", default=None,
                    help="semgrep 可执行文件；缺省按 PATH 找，找不到就只报 scoreline")
    args = ap.parse_args(argv)

    corpus = args.corpus.expanduser()
    if not corpus.is_dir():
        raise SystemExit(f"corpus not found: {corpus}")

    sl = scoreline_hits(corpus)

    if args.semgrep_json:
        payload = load_semgrep_snapshot(args.semgrep_json)
    else:
        binary = args.semgrep_bin or shutil.which("semgrep")
        if binary is None:
            return report(corpus, sl, None)
        payload = run_semgrep(corpus, binary)

    return report(corpus, sl, semgrep_hits(payload, corpus))


if __name__ == "__main__":
    raise SystemExit(main())
