# 样例报告：在一份真实 harness 上跑出来的四个发现

语料：四个公开评测仓库的浅克隆（`git clone --depth 1`），共 1059 个 `.py`。

| # | 规则 | 位置 | 一句话 |
|---|---|---|---|
| 1 | `ERROR_FOLDED_INTO_SCORE` | `tau-bench/tau_bench/run.py:186` | 记录里写了 `info={"error": ..., "traceback": ...}`（`:93`），但平均分只读 `reward` |
| 2 | `DENOMINATOR_DRIFT` | `tau-bench/tau_bench/run.py:195` | `pass^k` 的分母是 `num_trials = len(set(r.trial))`（`:184`），所有任务共用 |
| 3 | `ERROR_TEXT_AS_OUTPUT` | `simple-evals/sampler/chat_completion_sampler.py:83` | BadRequestError 时返回 `response_text="No response (bad request)."` |
| 4 | `ERROR_TEXT_AS_OUTPUT` | `simple-evals/mgsm_eval.py:170` | `except Exception: response_text = ""`，随后照常 `parse_answer` + 打分 |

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

`tau_bench/model_utils/api/datapoint.py:104` 甚至有 `is_error: bool` 字段——
**通道存在，聚合不用。**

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
