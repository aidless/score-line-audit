"""CLI / selftest / prove-red 的 RED 测试（先写，实现后写）。

判据（照 AGENTS.md 8/21/26）：
  - scan 有发现 -> exit 1；无发现 -> exit 0；用法错 -> exit 2。
  - selftest：每条规则必须「坏例必报、好例不报」；全部通过 exit 0，任一失败 exit 1。
  - prove-red：每个变异必须让对应断言变红；若某变异**没能**让断言变红 = 该断言是装饰
    -> prove-red 必须自己 exit 1 并点名是哪个变异。
"""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "scoreline", *args],
        cwd=ROOT, capture_output=True, text=True,
    )


# ------------------------------------------------------------------ scan

def test_scan_clean_file_exits_zero(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text("print('nothing here')\n", encoding="utf-8")
    r = run_cli("scan", str(f))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "NO_FINDINGS" in r.stdout


def test_scan_bad_file_exits_one_and_names_rule(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text(textwrap.dedent('''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=0.0, info={"error": str(e)})

        def display(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
    '''), encoding="utf-8")
    r = run_cli("scan", str(f))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout


def test_scan_json_mode_is_machine_readable(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text(textwrap.dedent('''
        from math import comb
        def display(results):
            num_trials = len(set([r.trial for r in results]))
            out = {}
            for k in range(1, num_trials + 1):
                s = 0
                for c in {1: 2}.values():
                    s += comb(c, k) / comb(num_trials, k)
                out[k] = s
            return out
    '''), encoding="utf-8")
    r = run_cli("scan", "--json", str(f))
    payload = json.loads(r.stdout)
    assert payload["findings"], payload
    f0 = payload["findings"][0]
    for key in ("rule", "path", "line", "message", "evidence"):
        assert key in f0, f0
    assert f0["line"] > 0


def test_scan_missing_path_exits_two(tmp_path):
    r = run_cli("scan", str(tmp_path / "nope.py"))
    assert r.returncode == 2, (r.stdout, r.stderr)


# --------------------------------------------------------------- selftest

def test_selftest_exits_zero_when_every_rule_has_red_and_green():
    r = run_cli("selftest")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "PASS" in r.stdout


def test_selftest_reports_each_rule_by_name():
    r = run_cli("selftest")
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout
    assert "DENOMINATOR_DRIFT" in r.stdout


# --------------------------------------------------------------- prove-red

def test_prove_red_exits_zero_when_all_mutations_turn_red():
    r = run_cli("prove-red")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "MUTATION" in r.stdout


def test_prove_red_names_the_weakest_link():
    """prove-red 必须报出它证明的变异清单，否则无法判断它测了什么。"""
    r = run_cli("prove-red")
    assert "disable_rule_A" in r.stdout and "disable_rule_B" in r.stdout


def test_selftest_covers_all_three_rules_including_error_text():
    """规则 C 也必须在 selftest 里有红绿用例（AGENTS.md 8/21：每条断言都要能红）。"""
    r = run_cli("selftest")
    assert "ERROR_TEXT_AS_OUTPUT" in r.stdout, r.stdout


def test_selftest_includes_the_corpus_false_positive_guard():
    """真代码抓出来的假阳性（文件读取占位文案）必须被固化成 selftest 用例。"""
    r = run_cli("selftest")
    assert "C_ingestion_not_scoring" in r.stdout, r.stdout


def test_prove_red_covers_rule_c():
    r = run_cli("prove-red")
    assert "disable_rule_C" in r.stdout, r.stdout


def test_version_flag_matches_package_version():
    """`scoreline --version` 与 `scoreline/__init__.py` 的 `__version__` 必须同一个数。

    装成命令行工具（pyproject 的 console_scripts）之后，用户问版本的第一入口就是它；
    两处各写一个数，迟早漂移成「报的版本不是跑的那份代码」。
    """
    from scoreline import __version__

    r = run_cli("--version")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout.strip() == f"scoreline {__version__}"


# ---------------------------------------------------------- 空语料（2026-12-05）
# 判据：目录指错 / 只含非 .py 时，不能打印 NO_FINDINGS 然后 exit 0——
# 本工具存在的理由就是抓「看起来干净其实是没测」。空语料按自身语义是 INCOMPLETE。

def test_scan_empty_dir_is_incomplete_not_clean(tmp_path):
    r = run_cli("scan", str(tmp_path))
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "EMPTY_CORPUS" in r.stderr, r.stderr


def test_scan_dir_without_python_files_is_incomplete(tmp_path):
    (tmp_path / "notes.txt").write_text("not python\n", encoding="utf-8")
    r = run_cli("scan", str(tmp_path))
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "EMPTY_CORPUS" in r.stderr, r.stderr


def test_scan_allow_empty_says_nothing_to_audit(tmp_path):
    r = run_cli("scan", "--allow-empty", str(tmp_path))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "NO_FINDINGS (0 file(s) parsed)" in r.stdout


def test_scan_empty_guard_does_not_mask_a_real_finding(tmp_path):
    (tmp_path / "bad.py").write_text(textwrap.dedent('''
        def run_one(idx):
            try:
                return R(task_id=idx, reward=float(x))
            except Exception as e:
                return R(task_id=idx, reward=0.0, info={"error": str(e)})

        def bad(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
    '''), encoding="utf-8")
    r = run_cli("scan", str(tmp_path))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout
