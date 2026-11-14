# 110 个未报的聚合点，逐个分档

日期：2026-11-14　｜　基线 commit：`ec21052`

## 为什么做这个

工具在语料上现在报 20 条。但「报了多少」不能回答「漏了多少」—— 尤其
`lm-evaluation-harness` 819 个文件曾长期是 `NO_FINDINGS`，那个 0 既可能是干净，
也可能是射程外。这份文件把 0 拆成可核对的分布。

## 方法

1. 扫全部 1059 个 `.py`，抽出所有聚合点：
   - **A 形态**：`_average_core(node)` 非空且不在排除守卫里；
   - **D 形态**：`_is_agg_call(node)` 且能取到接收者。
2. 减去已报的 20 条，剩 **110** 个未报点。
3. 对每个未报点，按「有错误通道吗 → 名字像分数吗 → 有排除痕迹吗」三问归档。

脚本是 `scoreline/rules.py` 里同一批私有函数（`_error_dict_sites` / `_scope_has_error_words`
/ `_names_that_are_scores` / `_has_error_guard` / `_has_exclusion_chain`），不是复写判据。

## 结果

```
未报聚合点总数: 110

### A:无错误通道: 65
### D:无错误通道: 45
```

**没有第三个桶。** 110 个未报点全部落在「这个函数作用域里没有 error 字样、整个文件也没有
error dict」—— 也就是说，错误在这个位置**不可能被折叠进分数**，因为这里根本没有「错误」
这个概念。

典型样本（都逐一读过源码）：

| 位置 | 表达式 | 为什么沉默是对的 |
|---|---|---|
| `lm_eval/api/metrics.py:36` | `sum(arr) / len(arr)` | 通用数学工具，`arr` 是任意数组 |
| `lm_eval/api/metrics.py:695` | `sum([metric*size ...]) / sum(sizes)` | 跨子任务加权平均，权重是样本数；无错误概念 |
| `lm_eval/tasks/acpbench/gen_2shot/acp_utils.py:726` | `sum(self.scores) / len(self.scores)` | `self.scores` 由 `add_scores` 灌入的纯分数列表 |
| `SWE-bench/.../eval_retrieval.py:55-57` | `np.mean(recalls)` | 检索召回率，输入是 ID 匹配结果 |
| `SWE-bench/.../modeling_flash_llama.py:61` | `hidden_states.pow(2).mean(-1)` | RMSNorm 内部，与评测无关 |
| `llm-bulls-and-cows-benchmark/src/benchmark.py:283` | `np.mean(turns_to_win)` | 轮次统计 |

## 这个结果能支持什么，不能支持什么

**能支持**：在「错误以 `exception` / `error` 字段 / NaN 占位值出现」这类形态上，
工具在这 1059 个文件里没有漏报 —— 因为所有未报点都不存在这种上下文。

**不能支持**：

- **错误可能通过函数参数进来**。`aggregate_subtask_metrics(metrics, sizes)` 的 `metrics`
  若是上游算出来的 NaN，静态看不到。这类要靠运行日志。
- **错误可能被编码成魔法值**（`-1`、`""`、`"N/A"`），而代码里一个字都不提 error。
  本工具对此完全失明。
- **样本是这五个仓库**。换一个仓库，「无错误通道」的比例会变；这条结论不能外推。
- **没有覆盖 `.apply(lambda ...)` 内部的算术**、`groupby(...).sum()` 的分母语义。

## 与 P2 那次口径纠错的关系

上一轮把「D4 跳过 32/66」当成漏报率，是同一个错误的镜像：分母选错，结论就反。
这次的分母是**未报聚合点**，分子是「其中有多少真的该报」= 0。
两个数一起看才有意义：`18 报出（聚合类规则）/ 128 聚合点 / 0 在该报处漏报`。
（总报出 20 条里另有 2 条 `ERROR_TEXT_AS_OUTPUT`，判的是 `except` 的返回值，不是聚合点。）
