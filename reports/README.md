# 样例报告：在一份真实 harness 上跑出来的二十个发现

语料：**六个目录**共 1059 个 `.py`——其中五个公开评测仓库的浅克隆（`git clone --depth 1`，
`git rev-list --count HEAD` 均为 1）占 **1053** 个，另 6 个是本仓库自己的 scratch
（`fixtures/` 5 个 + `tool/scan.py` 1 个）。第六个目录 `evalscope/` 是坏克隆
（`No commits yet`，只有 `.git`），含 0 个 `.py`，不计入。

公开克隆：`simple-evals` 20 / `tau-bench` 94 / `SWE-bench` 109 / `lm-evaluation-harness` 819 /
`llm-bulls-and-cows-benchmark` 11 = 1053。

| # | 规则 | 位置 | 一句话 |
|---|---|---|---|
| 1 | `ERROR_FOLDED_INTO_SCORE` | `tau-bench/tau_bench/run.py:186` | 记录里写了 `info={"error": ..., "traceback": ...}`（`:93`），但平均分只读 `reward` |
| 2 | `DENOMINATOR_DRIFT` | `tau-bench/tau_bench/run.py:195` | `pass^k` 的分母是 `num_trials = len(set(r.trial))`（`:184`），所有任务共用 |
| 3 | `ERROR_TEXT_AS_OUTPUT` | `simple-evals/sampler/chat_completion_sampler.py:83` | BadRequestError 时返回 `response_text="No response (bad request)."` |
| 4 | `ERROR_TEXT_AS_OUTPUT` | `simple-evals/mgsm_eval.py:170` | `except Exception: response_text = ""`；同一 `try` 里的 `actual_queried_prompt_messages`（`:168`）在异常路径上**未绑定**，`:177` 一读就 `UnboundLocalError`——这条路径的结局是整条 eval 崩，不是静默算低分 |
| 5–20 | `DATAFRAME_ERROR_FOLDED` | `lm-evaluation-harness/lm_eval/tasks/{careqa,meddialog,mediqa_qa2019,medtext,meqsum,mimic_repsum,mts_dialog,olaph}/utils*.py` 各 2 条 | 每个模板的 `bleurt_scores` / `bert_scores` 在 `except` 里被赋成 `[np.NAN]`，随后 `np.mean(...)` 吃进去 —— 一个样本出错，整个任务分数变 NaN。详见 `reports/RULE-D-2026-11-14.md` |

## 发现 1+2 的代码对照

```python
# tau_bench/run.py:89-96  —— 错误被忠实地记下来了
except Exception as e:
    result = EnvRunResult(
        task_id=idx,
        reward=0.0,                                     # ← 但这里写成 0 分
        info={"error": str(e), "traceback": traceback.format_exc()},
    )

# tau_bench/run.py:185-186  —— 算分那一行不看 error
rewards = [r.reward for r in results]
avg_reward = sum(rewards) / len(rewards)

# tau_bench/run.py:184, 195-199  —— 分母是所有任务共用的全局 max
num_trials = len(set([r.trial for r in results]))
for k in range(1, num_trials + 1):
    sum_task_pass_hat_k += comb(c, k) / comb(num_trials, k)
```

`tau_bench/model_utils/api/datapoint.py:104` 有 `is_error: bool` 字段，但**那不属于这条主路径**：
`EvaluationResult` 只在 `model_utils/api/` 内部流转，`run.py:3-17` 的 import 里没有它
（`model_utils/__init__.py:12` 的再导出也没被 `run.py` 使用）。所以发现 1 的准确表述是
「`run.py` 自己把 error 记进了 `info` 却不读」，**不是**「有现成通道不用」。

## 分母漂移的算术后果（可复跑）

`tests/test_arithmetic.py` 复刻 `run.py:184-199` 的算法：

| 场景 | 仓库算法 | 每任务 n_i |
|---|---|---|
| task1 四次全成功 / task2 只留两行 | `pass^1 = 0.75`，`pass^4 = 0.5` | `pass^1 = 1.00`（n=2） |
| 都跑满 | 一致 | 一致 |

**边界**：不能说 tau-bench README 里那些 `Pass^k` 数字错了——那要它自己的 run 日志。
只能说机制在，数字是否受影响不可判。

## 排除掉的假阳性（也是产物）

第一次全语料扫描报了 5 条，其中
`SWE-bench/swebench/inference/make_datasets/utils.py:289` 的
`content = "[BINARY DATA FILE]"` 是**读文件**的占位，与评分无关。
修法：把 `content`/`answer`/`text` 从「模型输出字段」里移出，并给赋值形态加
「所在函数必须涉及评分/解码」的场景约束。修后全语料 **4 条**，这条假阳性消失，
并固化成 `selftest` 的 `C_ingestion_not_scoring` 用例。

## 覆盖率与漏报（如实）

- 扫了 1059 个 `.py`，4 条发现。**这 4 条都被人眼在源码里核对过上下文。**
- **没有做的**：lm-evaluation-harness 里的错误处理我没能给出可判的实例（它的
  `is_error` 用于答案解析而非运行失败），因此本报告不声称它有问题。
- 漏报风险：只认 `sum(x)/len(x)` 与 `comb(c,k)/comb(n,k)` 两种聚合形态；
  numpy/pandas 的 `mean()`/`groupby` 聚合目前**扫不到**（未实现，不是已排除）。
- 守卫只在**单个函数作用域内**做数据流（AUDIT-2026-11-12 修法之一）。跨函数传分数的
  写法会漏报；全语料实测「跨函数共用同名分数变量」当前 0 例，所以本次结论不受影响，
  但换仓库会咬。
- 「这是不是分数聚合」的判据放过 32/66 个 `sum/len` 聚合点（改之前 40/66），
  漏掉的多是多标签投票与计数，不是分数；这条比例随语料变，不是常数。
  66/32/40 三个数现在被 `tests/test_range_metrics.py` 钉死（改判据会红）；
  同文件还记了两条**已知真漏**：`f1_list`/`bleu`/`rouge` 这类指标名不在 `SCORE_TOKENS`
  里，以及三处证据全缺席的裸 `sum(vals)/len(vals)`。
