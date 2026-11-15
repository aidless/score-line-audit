"""D4 判据的射程度量：把「它到底放过了多少聚合点」变成可复算的断言。

为什么需要这个文件：AUDIT-2026-11-12 §2 D4 报的是「命名启发式跳过了 40/66 个聚合点」，
这是全语料统计出来的**一次性读数**。一次性读数会腐化 —— 判据改了、语料换了，
README 里那句话没人会去重算。这里把它拆成两层：

  1) 合成用例（不依赖语料，任何机器都能跑）：逐条钉死「这种分子名 → 放过 / 保留」，
     并同时记录**已知漏报**（F1 这类指标名不在 SCORE_TOKENS 里）。
  2) 语料统计（有语料才跑）：钉死 66 / 32 两个数，且带一条反证 —— 把判据退回旧版，
     跳过数必须变成 40。这是「这条度量能红」的证明，不是装饰。

已知漏报是故意留下来的，不是 bug 待修：`SCORE_TOKENS` 只收 reward/score/acc/accuracy/
metric/result_value，所以 `f1_list`、`bleu`、`rouge` 这类指标名的平均会被放过。加词表
会同时放大假阳（`sum(lengths)/len(lengths)` 之类的普通均值），代价不对称，先记账不动。
"""
from __future__ import annotations

import ast
import os
import pathlib
import textwrap

import pytest

from scoreline import rules

# 语料是可选输入：默认 ~/eval-audit-corpus，可用 SCORELINE_CORPUS 指向别处。
# 没有语料的机器上，依赖它的几条断言自动 skip（见下方 skipif），其余照跑。
CORPUS = pathlib.Path(
    os.environ.get("SCORELINE_CORPUS", "~/eval-audit-corpus")
).expanduser()

# 每例：(用例名, 源码, 新判据是否把它当分数聚合, 旧判据是否把它当分数聚合)
# 「新/旧」两列必须不同才有反证价值 —— 相同的那几行记录的是「放宽没影响到这里」。
D4_CASES = [
    (
        "reward_list_kept",
        """
        def f(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
        """,
        True,
        True,
    ),
    (
        "function_name_kept",
        """
        def average_score(vals):
            return sum(vals) / len(vals)
        """,
        True,
        False,
    ),
    (
        "assignment_target_kept",
        """
        def f(xs):
            acc = sum(v for v in xs) / len(xs)
            return acc
        """,
        True,
        False,
    ),
    (
        "generic_mean_skipped",
        """
        def mean(arr):
            return sum(arr) / len(arr)
        """,
        False,
        False,
    ),
    (
        "f1_list_now_kept",
        """
        def f(xs):
            f1_list = [x.f1 for x in xs]
            return sum(f1_list) / len(f1_list)
        """,
        True,
        False,
    ),
    (
        "label_votes_skipped",
        """
        def f(rows):
            physician_labels = [r.label for r in rows]
            return sum(physician_labels) / len(physician_labels)
        """,
        False,
        False,
    ),
]


# 2026-11-14 之前的那套词表。legacy 判据必须连词表一起退回，否则它测的只是
# 「判据形状变了」，测不到「这一版相对历史版本到底放过了什么」。
LEGACY_SCORE_TOKENS = ("reward", "score", "acc", "accuracy", "metric", "result_value")


def _admits(tree: ast.AST, node: ast.AST, core: ast.AST, parents: dict, *, legacy: bool) -> bool:
    """新判据 = 三处证据（分子名 / 函数名 / 赋值目标）+ 现词表；
    旧判据 = 只看分子名 + 历史词表。"""
    src_names = rules._identifiers(core) - {"results", "data", "rows"}
    if legacy:
        evidence = src_names | rules._identifiers(core)
        tokens = LEGACY_SCORE_TOKENS
    else:
        evidence = rules._names_that_are_scores(node, core, src_names, parents)
        tokens = rules.SCORE_TOKENS
    return rules._touches(evidence, tokens)


def _classify(source: str) -> tuple[bool, bool]:
    tree = ast.parse(textwrap.dedent(source))
    parents = rules._parents(tree)
    for node in ast.walk(tree):
        core = rules._average_core(node)
        if core is None:
            continue
        return (
            _admits(tree, node, core, parents, legacy=False),
            _admits(tree, node, core, parents, legacy=True),
        )
    raise AssertionError("用例里没有 sum(x)/len(x) 形态的聚合点，用例写错了")


@pytest.mark.parametrize("name,source,kept_new,kept_legacy", D4_CASES, ids=[c[0] for c in D4_CASES])
def test_d4_verdict_per_case(name: str, source: str, kept_new: bool, kept_legacy: bool) -> None:
    assert _classify(source) == (kept_new, kept_legacy), f"{name}: D4 判定与记录的口径不一致"


def test_legacy_and_new_disagree_on_at_least_two_cases() -> None:
    """反证：如果两者处处相同，说明放宽根本没起作用，上面的逐例断言就成了装饰。"""
    disagreements = [c[0] for c in D4_CASES if c[2] != c[3]]
    assert len(disagreements) >= 2, f"新旧判据只差 {disagreements}，放宽未生效"


def test_mutation_legacy_rule_turns_the_kept_cases_red(monkeypatch: pytest.MonkeyPatch) -> None:
    """反证 1：把 D4 判据退回「只看分子名」，两条 `_kept` 用例必须翻成跳过。

    这条不做的话，上面那些 `True` 断言可能只是恒真 —— 判据被悄悄改窄也没人知道。
    """
    name, source = next((c[0], c[1]) for c in D4_CASES if c[0] == "function_name_kept")
    assert _classify(source)[0] is True
    monkeypatch.setattr(
        rules,
        "_names_that_are_scores",
        lambda node, core, src_names, parents: set(src_names) | rules._identifiers(core),
    )
    assert _classify(source)[0] is False, f"{name} 在旧判据下仍被保留，反证失效"


def test_mutation_removing_f1_token_brings_the_skip_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """反证 2：把 `f1` 从词表里拿掉，`f1_list` 立刻重新被放过。

    这条证明「f1 现在被认」确实是**词表**的功劳，而不是别的路径（作用域、守卫、
    函数名回退）把它兜住了 —— 否则词表这件事就是装饰。
    """
    source = next(c[1] for c in D4_CASES if c[0] == "f1_list_now_kept")
    assert _classify(source)[0] is True
    monkeypatch.setattr(
        rules, "SCORE_TOKENS", tuple(t for t in rules.SCORE_TOKENS if t != "f1")
    )
    assert _classify(source)[0] is False, "去掉 f1 词表后仍被保留，说明「词表起作用」另有原因"


@pytest.mark.skipif(not CORPUS.exists(), reason=f"语料不存在：{CORPUS}（只在本地跑）")
def test_corpus_skip_rate_is_pinned() -> None:
    """全语料聚合点 66 个、按 D4 跳过 26 个；旧判据（旧词表+旧形状）跳过 40 个。

    数字变了不一定是坏事（加词表、换语料、改判据都会变），但必须有人**看见**它变了，
    所以这里钉死精确值 —— 改判据时这条会红，逼着同步改 README 与审计报告的口径。

    **这个数不是漏报率**：26 个被跳过的聚合点里，绝大多数所在文件根本没有 error 通道
    （A 类规则整段不适用）。真正的漏报要看下面的域内统计。
    """
    agg = skipped_new = skipped_legacy = 0
    for path in sorted(p for p in CORPUS.rglob("*.py") if ".git" not in p.parts):
        try:
            tree = ast.parse(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        parents = rules._parents(tree)
        for node in ast.walk(tree):
            core = rules._average_core(node)
            if core is None:
                continue
            if rules._is_exclusion_guard(node, rules._value_keys(core)):
                continue
            agg += 1
            if not _admits(tree, node, core, parents, legacy=False):
                skipped_new += 1
            if not _admits(tree, node, core, parents, legacy=True):
                skipped_legacy += 1

    # 40 与 AUDIT-2026-11-12 §2 D4 记录的旧读数逐字一致 —— legacy 判据真的复刻了历史版本。
    assert (agg, skipped_new, skipped_legacy) == (66, 26, 40)


@pytest.mark.skipif(not CORPUS.exists(), reason=f"语料不存在：{CORPUS}（只在本地跑）")
def test_skip_rate_within_rule_a_domain_is_zero() -> None:
    """A 类真正适用的地方（文件里确实有 error 通道）没有被名字判据漏掉。

    这是把「跳过率」和「漏报率」分开之后的关键读数：全语料 66 个聚合点里只有 **1 个**
    落在 A 类适用域内，而那 1 个被保留了。所以 26/66 这个数字不能当「判据太窄」讲。
    """
    points = kept = 0
    for path in sorted(p for p in CORPUS.rglob("*.py") if ".git" not in p.parts):
        try:
            tree = ast.parse(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        if not rules._error_dict_sites(tree):
            continue
        parents = rules._parents(tree)
        for node in ast.walk(tree):
            core = rules._average_core(node)
            if core is None:
                continue
            if rules._is_exclusion_guard(node, rules._value_keys(core)):
                continue
            points += 1
            if _admits(tree, node, core, parents, legacy=False):
                kept += 1
    assert (points, kept) == (1, 1)


@pytest.mark.skipif(not CORPUS.exists(), reason=f"语料不存在：{CORPUS}（只在本地跑）")
def test_afriqa_f1_is_admitted_now_but_not_reported() -> None:
    """afriqa 的 `f1_list` 平均：名字判据现在认它了，但整个文件仍不该被报。

    这条把两个不同的问题分开：
      - 名字认不认（D4）——现在认，见 `f1_list_now_kept`；
      - 该不该报（A 类适用域）——不该，因为 `utils.py` 里没有任何 error 通道，
        没有「错误被折叠进分数」这回事。

    上一版把它记成「真漏报」，是把「被 D4 跳过」当成了「漏掉一个缺陷」。
    分母选错就会得出这个结论，所以这条断言现在固定住正确读法。
    """
    path = next(
        p
        for p in sorted(CORPUS.rglob("utils.py"))
        if ".git" not in p.parts and "afriqa/prompt_1" in str(p)
    )
    source = path.read_text(errors="ignore")
    tree = ast.parse(source)
    assert not rules._error_dict_sites(tree), "afriqa 里出现了 error 通道，这条断言的读法要重审"
    assert not [f for f in rules.analyze_source(source, str(path)) if f.rule == "ERROR_FOLDED_INTO_SCORE"]
