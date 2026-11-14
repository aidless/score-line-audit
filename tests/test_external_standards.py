"""外部标准三件套的 RED 测试：SARIF 2.1.0 输出、行内抑制、baseline。

外部依据（原文与链接见 reports/EXTERNAL-STANDARDS.md）：
  - SARIF 2.1.0（OASIS 标准，GitHub code scanning 消费它）：`runs[].tool` 是 run 的
    唯一必填字段，`tool.driver.name` 是其中唯一必填内容。本文件用 OASIS 官方
    draft-04 schema 做硬校验，而不是靠我读文档的印象。
  - bandit `# nosec B602, B607`：抑制**必须能带规则 id**——官方给的理由是
    「防止以后有人往同一行加了别的缺陷，被同一个 nosec 一起吞掉」。
  - bandit / ruff 都会报告「抑制了多少条」，不静默吞掉。

判据（照 AGENTS.md 8/21/37）：每条断言先能红（功能不存在时），再能绿（实现后）；
并且必须有一条「不抑制时两条规则都报」的反向断言——否则抑制测试可能在
「本来什么都没报」的空转状态下假绿。
"""
import hashlib
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema" / "sarif-schema-2.1.0.json"
# 官方 OASIS 文件的原样字节（sha256），换了文件必须显式改这里，不能悄悄漂移
SCHEMA_SHA256 = "c3b4bb2d6093897483348925aaa73af03b3e3f4bd4ca38cef26dcb4212a2682e"

A_AND_C = '''
def run_one(idx):
    try:
        return R(task_id=idx, reward=float(x))
    except Exception as e:
        return R(task_id=idx, reward=0.0, info={"error": str(e)})

def display(results):
    rewards = [r.reward for r in results]
    return sum(rewards) / len(rewards)

def call(self, message_list):
    try:
        return SamplerResponse(response_text=self.client.create(model=self.model))
    except BadRequestError as e:
        return SamplerResponse(response_text="No response (bad request).")
'''


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "scoreline", *args],
        cwd=ROOT, capture_output=True, text=True,
    )


def write_bad(tmp_path, source=A_AND_C, name="bad.py"):
    f = tmp_path / name
    f.write_text(textwrap.dedent(source), encoding="utf-8")
    return f


def sarif_of(tmp_path, source=A_AND_C, name="bad.py", *extra):
    f = write_bad(tmp_path, source, name)
    r = run_cli("scan", str(f), "--format", "sarif", *extra)
    assert r.returncode in (0, 1), (r.stdout, r.stderr)
    return json.loads(r.stdout), r


# ------------------------------------------------------------ 反向断言（非空性）

def test_both_rules_fire_without_suppression(tmp_path):
    """前提：不抑制时两条都报。否则后面每条抑制测试都可能是在空转。"""
    f = write_bad(tmp_path)
    r = run_cli("scan", str(f))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout
    assert "ERROR_TEXT_AS_OUTPUT" in r.stdout


# ------------------------------------------------------------------- SARIF

def test_vendored_schema_is_the_official_oasis_file():
    got = hashlib.sha256(SCHEMA.read_bytes()).hexdigest()
    assert got == SCHEMA_SHA256, "schema 文件变了：确认是 OASIS 官方原样字节再更新常量"


def test_sarif_validates_against_oasis_schema(tmp_path):
    try:
        from jsonschema import Draft4Validator
    except ImportError:  # 不是通过，是没测
        pytest.skip("jsonschema 未安装：schema 校验没跑，不能当作已验证")
    doc, _ = sarif_of(tmp_path)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    errors = sorted(Draft4Validator(schema).iter_errors(doc),
                    key=lambda e: list(e.absolute_path))
    assert not errors, [("/".join(map(str, e.absolute_path)), e.message[:200]) for e in errors]


def test_sarif_minimum_structure(tmp_path):
    """不依赖 jsonschema 也成立的最小结构（与官方 schema 的必填项一致）。"""
    doc, _ = sarif_of(tmp_path)
    assert doc["version"] == "2.1.0"
    runs = doc["runs"]
    assert len(runs) == 1
    driver = runs[0]["tool"]["driver"]
    assert driver["name"] == "scoreline"
    assert driver["version"]
    assert driver["informationUri"]
    res = runs[0]["results"]
    assert len(res) == 2, res
    for item in res:
        assert item["ruleId"]
        assert item["level"] in ("error", "warning", "note")
        assert item["message"]["text"]
        loc = item["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"]["uriBaseId"] == "%SRCROOT%"
        assert not loc["artifactLocation"]["uri"].startswith("/")
        assert "\\" not in loc["artifactLocation"]["uri"]
        assert loc["region"]["startLine"] >= 1


def test_sarif_rule_index_matches_rules_array(tmp_path):
    doc, _ = sarif_of(tmp_path)
    run = doc["runs"][0]
    rules = run["tool"]["driver"]["rules"]
    for item in run["results"]:
        assert 0 <= item["ruleIndex"] < len(rules)
        assert rules[item["ruleIndex"]]["id"] == item["ruleId"]


def test_sarif_rule_metadata_is_complete(tmp_path):
    doc, _ = sarif_of(tmp_path)
    for rule in doc["runs"][0]["tool"]["driver"]["rules"]:
        assert rule["id"]
        assert rule["name"]
        assert rule["shortDescription"]["text"]
        assert rule["defaultConfiguration"]["level"] in ("error", "warning", "note")
        assert rule["helpUri"].startswith("http")


def test_sarif_fingerprint_survives_line_shift(tmp_path):
    """partialFingerprints 的用处就是跨运行认同一处发现：行号漂移不该让它失配。"""
    a, _ = sarif_of(tmp_path, name="a.py")
    shifted = "\n\n\n" + textwrap.dedent(A_AND_C)
    (tmp_path / "a.py").write_text(shifted, encoding="utf-8")
    r = run_cli("scan", str(tmp_path / "a.py"), "--format", "sarif")
    b = json.loads(r.stdout)

    def fps(doc):
        out = {}
        for item in doc["runs"][0]["results"]:
            out[item["ruleId"]] = item["partialFingerprints"]
        return out

    fa, fb = fps(a), fps(b)
    assert set(fa) == set(fb)
    for rule in fa:
        assert list(fa[rule].values())[0] == list(fb[rule].values())[0], rule


# ------------------------------------------------------- 行内抑制（bandit 式）

def test_ignore_specific_rule_silences_only_that_rule(tmp_path):
    src = A_AND_C.replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / len(rewards)  # scoreline: ignore[ERROR_FOLDED_INTO_SCORE]",
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "ERROR_FOLDED_INTO_SCORE" not in r.stdout
    assert "ERROR_TEXT_AS_OUTPUT" in r.stdout


def test_ignore_without_brackets_silences_all_rules_on_that_line(tmp_path):
    src = A_AND_C.replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / len(rewards)  # scoreline: ignore",
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    assert "ERROR_FOLDED_INTO_SCORE" not in r.stdout
    assert "ERROR_TEXT_AS_OUTPUT" in r.stdout


def test_ignore_on_another_line_does_not_apply(tmp_path):
    src = A_AND_C.replace(
        "    rewards = [r.reward for r in results]",
        "    rewards = [r.reward for r in results]  # scoreline: ignore[ERROR_FOLDED_INTO_SCORE]",
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    assert r.returncode == 1
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout, "注释在上一行不该抑制聚合行的发现"


def test_suppressed_count_is_printed_not_silently_swallowed(tmp_path):
    src = A_AND_C.replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / len(rewards)  # scoreline: ignore[ERROR_FOLDED_INTO_SCORE]",
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    # 不能只查子串 "suppressed"：pytest 的 tmp_path 目录名里就带这个测试名
    # （.../test_suppressed_count_is_pr0/bad.py），路径一打出来断言就假绿了。
    assert re.search(r"\b\d+ suppressed\b", r.stdout), r.stdout


def test_unknown_rule_name_in_ignore_is_reported(tmp_path):
    src = A_AND_C.replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / len(rewards)  # scoreline: ignore[ERROR_FOLDED]",
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    assert "UNKNOWN_RULE" in r.stderr, r.stderr
    assert "ERROR_FOLDED_INTO_SCORE" in r.stdout, "拼错的规则名不能变成「全都抑制」"


def test_all_suppressed_exits_zero_but_says_so(tmp_path):
    src = A_AND_C.replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / len(rewards)  # scoreline: ignore",
    ).replace(
        '        return SamplerResponse(response_text="No response (bad request).")',
        '        return SamplerResponse(response_text="No response (bad request).")  # scoreline: ignore',
    )
    f = write_bad(tmp_path, src)
    r = run_cli("scan", str(f))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "suppressed" in r.stdout.lower()
    assert "NO_FINDINGS" not in r.stdout, "全都抑制掉了不等于干净"


# ------------------------------------------------------------- baseline

def test_baseline_suppresses_existing_findings(tmp_path):
    f = write_bad(tmp_path)
    base = tmp_path / "baseline.json"
    w = run_cli("scan", str(f), "--write-baseline", str(base))
    assert w.returncode == 0, (w.stdout, w.stderr)
    assert base.exists()
    r = run_cli("scan", str(f), "--baseline", str(base))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "suppressed" in r.stdout.lower()


def test_baseline_still_reports_a_new_file(tmp_path):
    f = write_bad(tmp_path, name="old.py")
    base = tmp_path / "baseline.json"
    run_cli("scan", str(f), "--write-baseline", str(base))
    new = write_bad(tmp_path, name="new.py")
    r = run_cli("scan", str(f), str(new), "--baseline", str(base))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "new.py" in r.stdout
    assert "old.py" not in r.stdout


def test_baseline_survives_line_shift_but_not_code_change(tmp_path):
    f = write_bad(tmp_path)
    base = tmp_path / "baseline.json"
    run_cli("scan", str(f), "--write-baseline", str(base))

    shifted = "\n\n" + textwrap.dedent(A_AND_C)
    f.write_text(shifted, encoding="utf-8")
    r_shift = run_cli("scan", str(f), "--baseline", str(base))
    assert r_shift.returncode == 0, ("行号漂移不该让 baseline 失配", r_shift.stdout)

    changed = textwrap.dedent(A_AND_C).replace(
        "    return sum(rewards) / len(rewards)",
        "    return sum(rewards) / (len(rewards) or 1)",
    )
    f.write_text(changed, encoding="utf-8")
    r_changed = run_cli("scan", str(f), "--baseline", str(base))
    assert r_changed.returncode == 1, ("代码改了就不该再被 baseline 吃掉", r_changed.stdout)


def test_json_reports_suppression_breakdown(tmp_path):
    f = write_bad(tmp_path)
    r = run_cli("scan", str(f), "--format", "json")
    doc = json.loads(r.stdout)
    assert "suppressed_inline" in doc
    assert "suppressed_baseline" in doc
    assert doc["suppressed_inline"] == []
    assert doc["suppressed_baseline"] == []


def test_json_flag_still_works_as_alias(tmp_path):
    f = write_bad(tmp_path)
    r = run_cli("scan", str(f), "--json")
    doc = json.loads(r.stdout)
    assert doc["findings"]
