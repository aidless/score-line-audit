"""P2：把 SCORE_TOKENS 放宽到能认 f1/bleu/rouge 这类指标名。

背景是语料里的两条**真漏**：`lm-evaluation-harness/lm_eval/tasks/afrobench/afriqa/prompt_1/utils.py:53`
与 `prompt_2/utils.py:53`，`src=['f1_list']` —— F1 分数的平均被 D4 判据跳过，因为 `f1`
不在 `SCORE_TOKENS`。

放宽必须付两笔代价，所以每条放宽都配一条反向断言：

1. 子串匹配（`_touches` 用 `t in low`），所以短词会命中无关名字 ——
   `em` 会命中 `item`/`problem`/`system`，`wer` 会命中 `answer`。这两个裸词**不收**，
   只收 `em_score`/`wer_score` 这种带后缀的写法。
2. 收进来之后，`arr`/`counts`/`physician_labels` 这类通用名仍然必须沉默，
   否则放宽就是把假阳换成了真阳。
"""
import textwrap

import pytest

from scoreline.rules import SCORE_TOKENS, analyze_source

# 让 A 类规则适用的最小上下文：文件里得有一处把错误记进 dict 的地方。
ERROR_CONTEXT = '''
def run_one(idx):
    try:
        return Result(task_id=idx, reward=float(reward))
    except Exception as e:
        return Result(task_id=idx, reward=0.0, info={"error": str(e)})
'''

# 每种指标名一个最小坏例：无排除守卫的平均 + 上面那段错误记录
BAD_BY_NAME = {
    "f1": "f1_list = [r.reward for r in results]",
    "bleu": "bleu = [r.reward for r in results]",
    "rouge": "rouge_l = [r.reward for r in results]",
    "exact_match": "exact_match = [r.reward for r in results]",
    "em_score": "em_score = [r.reward for r in results]",
    "wer_score": "wer_score = [r.reward for r in results]",
}

# 反向：这些名字必须继续沉默（短词子串会自己撞上来，所以逐条钉住）
QUIET_BY_NAME = {
    "items": "items = [r.reward for r in results]",
    "problem": "problem = [r.reward for r in results]",
    "answer": "answer = [r.reward for r in results]",
    "system": "system = [r.reward for r in results]",
}


def _source(assignment: str, funcname: str = "aggregate") -> str:
    """函数名刻意不叫 display_metrics —— 那个名字含 `metric`，
    会让判据靠函数名通过，测不到变量名到底认不认（这是第一版踩的假绿）。"""
    target = assignment.split("=")[0].strip()
    return textwrap.dedent(
        ERROR_CONTEXT
        + f"\ndef {funcname}(results):\n    "
        + assignment
        + f"\n    return sum({target}) / len({target})\n"
    )


@pytest.mark.parametrize("name", sorted(BAD_BY_NAME))
def test_metric_names_are_recognized(name):
    """指标名进来之后，这种「直接平均、无排除守卫」必须被报出来。"""
    findings = analyze_source(_source(BAD_BY_NAME[name]), f"{name}.py")
    assert [f.rule for f in findings] == ["ERROR_FOLDED_INTO_SCORE"], (
        f"{name} 没有被认成分数名；SCORE_TOKENS={SCORE_TOKENS}"
    )


@pytest.mark.parametrize("name", sorted(QUIET_BY_NAME))
def test_short_token_substrings_do_not_leak(name):
    """`em`/`wer` 这类短词不能按子串收，否则 item/problem/answer/system 全会误报。"""
    findings = analyze_source(_source(QUIET_BY_NAME[name]), f"{name}.py")
    assert findings == [], f"{name} 被误报了：{[f.rule for f in findings]}"


def test_bare_em_and_wer_are_not_tokens():
    """把「裸 em/wer 不收」写成断言，防止后来人图省事加回去。"""
    assert "em" not in SCORE_TOKENS
    assert "wer" not in SCORE_TOKENS


def test_afriqa_f1_is_admitted_by_d4_but_the_file_stays_quiet():
    """afriqa 的 `f1_list`：名字判据认了它，但整个文件仍不该被报。

    上一版把这里记成「真漏报」是错的 —— 那个文件里没有任何 error 通道，
    A 类规则（错误被折叠进分数）根本不适用。**「被 D4 跳过」不等于「漏掉一个缺陷」**，
    分母选错就会得出相反结论。这条同时固定住两件事：认名字、不越权报。
    """
    import pathlib

    path = (
        pathlib.Path.home()
        / "eval-audit-corpus/lm-evaluation-harness/lm_eval/tasks/afrobench/afriqa/prompt_1/utils.py"
    )
    if not path.exists():
        pytest.skip("本机没有 lm-evaluation-harness 语料")
    from scoreline import rules as R

    source = path.read_text(errors="ignore")
    assert not R._error_dict_sites(R.analyze_source.__globals__["ast"].parse(source)), (
        "afriqa 里出现 error 通道了，这条断言的读法要重审"
    )
    assert analyze_source(source, str(path)) == []
