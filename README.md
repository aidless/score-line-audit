# score-line-audit

**问题**：一个评测仓库报出的那个分数，是算出来的，还是被污染的？

本工具只看**聚合代码怎么搬数据**，不看模型本身。它打三类缺陷，每条都给出
`path:line`、能复跑的合成算例，以及一句「这会让分数往哪个方向偏」。

> 它不是「我帮你判断你的数字对不对」——那需要你的运行日志。
> 它只指出**算分那一行丢掉了一份你已经记录下来的信息**。后者可被静态验证，前者不能。

## 三条规则

| 规则 | 判什么 | 偏差方向 |
|---|---|---|
| `ERROR_FOLDED_INTO_SCORE` | 结果记录里有 error/traceback 字段，但算分表达式只读数值分、分子来源链上没有排除守卫 | 基础设施故障被计成**能力不足**（分数偏低） |
| `DENOMINATOR_DRIFT` | `pass^k` 用「全局最大 trial 数」当每任务分母 | 行数不齐时（异常、断点续跑、任务被跳过）**系统性压低**；k 超过某任务次数时折成 0 而不是「不可算」 |
| `ERROR_TEXT_AS_OUTPUT` | `except` 分支把错误文案（或空串/占位）塞进 `response_text`/`output`/`prediction` 等模型输出字段 | 下游把这段文案当作模型答错，与真答错**不可区分** |

## 用法

```bash
python3 -m scoreline scan path/to/harness/          # 有发现 exit 1；干净 exit 0；路径不存在 exit 2
python3 -m scoreline scan --json path/to/file.py    # 机器可读
python3 -m scoreline selftest                       # 每条规则「坏例必报 + 好例不报」
python3 -m scoreline prove-red                      # 变异测试：关掉规则，断言必须变红
```

## 自证（不是装饰）

```
$ python3 -m scoreline selftest
PASS  ERROR_FOLDED_INTO_SCORE  A_bad                    expected=hit     got=hit
PASS  ERROR_FOLDED_INTO_SCORE  A_good                   expected=silent  got=silent
PASS  ERROR_FOLDED_INTO_SCORE  A_no_error_field        expected=silent  got=silent
PASS  DENOMINATOR_DRIFT        B_bad                    expected=hit     got=hit
PASS  DENOMINATOR_DRIFT        B_good                   expected=silent  got=silent
PASS  ERROR_TEXT_AS_OUTPUT     C_bad_return             expected=hit     got=hit
PASS  ERROR_TEXT_AS_OUTPUT     C_good                   expected=silent  got=silent
PASS  ERROR_TEXT_AS_OUTPUT     C_ingestion_not_scoring expected=silent  got=silent
SELFTEST PASS (8 cases)

$ python3 -m scoreline prove-red
MUTATION disable_rule_A: turned_red=True
MUTATION disable_rule_B: turned_red=True
MUTATION disable_rule_C: turned_red=True
PROVE-RED PASS
```

`C_ingestion_not_scoring` 这条 GREEN 用例是**被真代码抓出来的假阳性**固化的：
`content = "[BINARY DATA FILE]"` 是「读到的文件内容」，不是模型输出，含 `content`
进输出字段列表会把它判成评分缺陷。这就是为什么要有一条好例专门守它。

## 缺陷只在特定条件下咬人（必须一起讲）

分母漂移的算术后果（`scoreline/arithmetic.py`，任何人可重跑 `tests/test_arithmetic.py`）：

| 场景 | 仓库算法 | 每任务自己的 n_i |
|---|---|---|
| task1 跑满 4 次全成功，task2 只有 2 行（异常/续跑） | `pass^1 = 0.75` | `pass^1 = 1.00`，且 n=2 |
| 两个任务都跑满 4 次 | 两把尺一致 | 一致 |

**正常跑满时不会咬人。** 说「这个 harness 的分数是错的」需要它自己的运行日志；本工具不做这个判断。

## 它做不到什么

- 只看静态语法，不执行、不读运行结果。
- 判不了「某条错误文案在这个模型上到底触发了几次」——那要看日志。
- `ERROR_TEXT_AS_OUTPUT` 的赋值形态是弱信号（裸变量名），因此加了「所在函数必须涉及评分/解码」的场景约束；`return` 形态是强信号（输出字段名），不加这个约束。
- 目前只支持 Python。
