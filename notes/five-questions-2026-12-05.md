# score-line-audit 五问（2026-12-05）

> 触发：AGENTS.local.md 第 23 条「每个项目跑一次五问」。本轮由主会话执行（未派子代理）。
> 仓：`score-line-audit`，HEAD 起点 `f99fe38`，本轮提交 `1b82e7d`。
> 题面：`.agent-memory/prompts/five-questions.md`（反造假约束：不许删测试/放宽断言/缩功能/换弱基线凑数；做不到就写做不到）。

## 一、问题是什么

一个评测仓库报出的分数，是算出来的还是被污染的？工具只审**聚合代码怎么搬数据**（四条静态规则），不看模型。所以五问的对象不是「模型多快」，而是「**这套静态审计自己会不会误判、会不会判绿空语料**」。

## 二、Q1 性能 ×100

实测口径：`python3 -m scoreline scan <dir>`，`time.perf_counter()`；机器 load 高（另一会话重负载），绝对值只做同进程比较。

| 测量 | 数字 |
|---|---|
| 扫 `gpgpu-kernel-lab`（60 个 .py） | **1.756 s**（user 1.213 / sys 0.161） |
| 解析 7 个包内文件（`ast.parse`） | **23.3 ms** |
| 四条规则 × 全部树遍历 | **126.8 ms** |
| 结论 | 规则遍历是解析的 **5.4×**；四条规则各走一遍 `ast.walk` ⇒ 同一棵树被走 4 次 |

**×100 不可达的判据**：地板是 `ast.parse` + 至少一次遍历；把四条规则合成单趟 visitor 最多省到 ~1/4 的遍历成本，端到端上限约 **2–3×**，量级与 `ast` 解析成本同阶。**写「做不到 100×」，瓶颈写明 = CPython AST 解析 + 四趟重复遍历。**

## 三、Q2 删掉一半代码保留功能

`wc -l`：包 1,738 行（7 文件），含 tests/experiments 全仓 4,163 行。

- 用 AST 反向查「定义但从不被引用」：7 个候选里 5 个是公开 API（`analyze_file`/`computable_counts`/`pass_hat_exceeding_one`/`repo_pass_hat_k_strict` 在 tests 或 experiments 里有引用）或合成用（`demo_partial_trials`）。
- **真死代码只有 2 个私有辅助**：`_has_error_channel`、`_names_in`（各 1 处命中即定义本身），合计约 10 行。
- 结论：**删一半不可能**。可安全删除上限 ≈ 0.6%（10/1738），删了会让 sec 3 的误判率变差（它们承载「error 字段是否在同一函数可见」的判据）。

## 四、Q3 边界与漏洞（本轮唯一真修）

**已修（`1b82e7d`）：空语料被判成干净。** 改前：

| 输入 | 改前 | 改后 |
|---|---|---|
| 存在的空目录 | `NO_FINDINGS (0 file(s) parsed)` **exit 0** | `EMPTY_CORPUS` **exit 3** |
| 只含 `notes.txt` 的目录 | exit 0 | exit 3 |
| `--allow-empty` + 空目录 | —（无此开关） | exit 0（显式承认没东西可审） |
| 含语法错文件 | exit 3 | exit 3（未被遮挡） |
| 含真发现 | exit 1 | exit 1（未被遮挡） |

为什么算漏洞而不是口味：本工具的存在理由就是抓「看起来干净其实是没测」，而它自己 `scan <指错的目录>` 会让 CI 变绿。按它自己的契约（「有文件解析不了 → exit 3，结果不完整不算干净」），空语料同属 INCOMPLETE。

其余边界（实测，未改）：
- 非法 UTF-8 的文件：`read_text(..., errors="ignore")` 解出后能 `ast.parse`，判 `parsed`（坏字节若在注释/字符串里，语义不变——**这是有意的宽容**，但坏字节若在字符串里会被替换成 U+FFFD，规则看不出来；属**已知边界**，未修）。
- 符号链接自环（`t2/loop -> ../t2`）：不递归死循环，1 文件退出 0。
- `--write-baseline` → `--baseline` 往返：干净仓 rc 0；`--format sarif` 输出通过 `json.load` 且 `version=2.1.0`、`runs` 长度 1。

## 五、Q4 假设无限时间，重审方案

现方案的根：**纯语法启发式**（「结果记录里有 error 键」+「算分表达式只读数值字段」），
所以它只能报「这一行丢掉了一份已记录的信息」，**无法判断这份信息是否真的会污染这个分数**
（README 第一节已诚实写明这一点）。

若时间无限，正确形态是**轻量污点分析**：从 `except` 分支里对 `reward`/`response_text`/`output` 的赋值点出发，
沿 SSA/别名传播到聚合函数的参数，再判「该值是否进入 `sum/np.mean` 的输入」。
代价：需要作用域/别名解析（`ast` 之外还要少量 CFG），并且要接受「跨函数、动态属性、getattr」上的漏报。
**回滚点**：四条规则保持纯函数签名 `rule_x(tree, path) -> [Finding]`，污点版可作为 `--dataflow` 的第二种后端，A/B 用现有 12 例 + fixtures 做等价性。

## 六、Q5 顶级工程师打磨一遍

- 契约面：exit 码表已补进 README（0/1/2/3 + `--allow-empty`）；`--version` 与 `scoreline/__init__.py` 的 `0.3.0` 一致。
- 自证面：`selftest` 12 例、`prove-red` 4 个变异全部确认会红（本轮各跑一次，均 PASS）；全量 `pytest` 116 → **120 passed**（新增 4 条空语料测试）。
- 待打磨（未做）：①`_has_error_channel`/`_names_in` 两个死私有函数可删；②`fixtures/` 里没有 `.py`，`scan fixtures` 现在会报 EMPTY_CORPUS——若要保留「示例扫描」用法，应给 fixtures 补一个带 .py 的子目录；③`errors="ignore"` 这条宽容策略没有写进 README 的「已知边界」。

## 七、待办（按性价比）

1. 把空语料语义补进 `docs/`（若存在）与 CHANGELOG（README 已改）。成本：1 处编辑。
2. 四规则合并单趟 visitor，实测端到端 2–3×（判据：同一 fixtures 上 `findings` 逐条相同 + 时间下降 ≥40%）。成本 ≈ 半天。
3. 污点后端（`--dataflow`）作为第二实现，A/B 判据「12 例 selftest 全对 + 现有仓库上不误报」。成本 ≈ 2 天。
4. 删两个死私有函数；给 fixtures 补 .py 示例。成本：15 分钟。
