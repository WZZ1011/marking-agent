# 评分规则与计算逻辑规范

> 状态：持续更新  
> 最后更新：2026-11-29  
> 本文区分“目标规则”和“当前实现”。没有标为已实现的规则，仍需按对应说明迁移下层模块。

## 1. 目标与边界

系统为每个专题计算一份可解释的 AI 得分，并向教师展示逐项扣分明细。

评分遵循以下原则：

1. 学生问题可以扣分，系统或基础设施问题不能扣学生分。
2. 抓住扣分重心而不是穷尽所有方面，尽可能减少没有必要的扣分项


## 2. 专题与规则配置

每个专题有独立 `total_score`。教师为以下六个评分规则配置整数百分比权重：

| 规则 | 标识 | 含义 |
|---|---|---|
| 格式错误 | `format_error` | 文档行距、页码格式不符合要求 |
| 章节缺失 | `chapter_missing` | 报告缺少必要章节 |
| AST 静态检查 | `ast_error` | 源码未满足专题预置的 AST 规则 |
| 运行无结果 | `running_no_result` | 编译失败、超时、崩溃等无法得到结果 |
| 运行结果错误 | `running_result_error` | 程序可运行，但输出与预期不符 |
| 文档语义分析 | `meaning_analysis` | 报告逻辑及报告与其他模块结果是否一致 |

报告与代码一致性（`report_code_match`）已退出评分，只作为评语中的展示信息；`RuleTypeEnum` 仍保留该值供 `doc_parsing` 使用。

当前约束：

- 六个评分规则必须全部存在；
- 每个权重为 `0..100` 的整数；
- 六个权重合计必须为 `100`；
- 权重为 `0` 只表示该类问题不扣分，不表示跳过该模块检查。

若未来彻底删除某个评分规则，必须同时处理教师权重、数据库规则记录和历史结果兼容，不能只删除 Python 枚举。

## 3. 统一评分模型

### 3.1 核心字段

| 字段 | 类型 | 含义 |
|---|---|---|
| `total_score` | `int` | 专题总分，必须大于保底分 `60` |
| `submission_complete` | `bool` | 是否同时提交了非空文档和非空源码 |
| `guaranteed_score` | `int` | 本次实际生效的保底分：完整提交且总分大于 60 时为 60，否则为 0 |
| `deductible_score` | `float` | 本次可扣分总额：`total_score - guaranteed_score` |
| `weight_percent` | `int` | 规则权重百分比 |
| `max_level` | `int` | 该规则最高扣分等级，必须大于 0 |
| `de_level` | `number` | 当前事实映射出的扣分等级，规范范围为 `0..max_level` |
| `max_points` | `float` | 该规则最多可扣的分数 |
| `unit_points` | `float` | 每提高一个扣分等级对应的分数 |
| `deducted_points` | `float` | 该规则实际扣除的分数 |
| `final_score` | `int` | 全专题最终得分 |

### 3.2 计算公式

提交完整性的判定：批阅时检查文档文件和源码文件是否都存在且大小大于 0。批量导入缺少源码时生成的 0 字节 `.cpp` 占位视为未提交完整。

```text
guaranteed_score = 60  if submission_complete and total_score > 60
                 = 0   otherwise
deductible_score = total_score - guaranteed_score

max_points = weight_percent / 100 * deductible_score
unit_points = max_points / max_level
applied_level = clamp(de_level, 0, max_level)
deducted_points = applied_level * unit_points
```

所有规则扣分累加后：

```text
raw_final_score = total_score - sum(deducted_points)
final_score = floor(clamp(raw_final_score, 0, total_score) + epsilon)
```

说明：

- 完整提交时扣分只在 `total_score - 60` 的范围内进行，最终得分不会低于 `60`；
- 提交不完整时不享受保底（`guaranteed_score=0`），仍按总分正常扣分，不是直接记 0 分；
- `de_level` 超过 `max_level` 时按满级处理；
- 权重为 0 时，`de_level` 仍可大于 0，用于说明“发现了问题但该维度不计分”；
- 最终分数向下取整；
- `epsilon` 用于吸收浮点累加误差；
- 逐项扣分保留未取整值，报告中的总分、总扣分和最终得分必须满足：

```text
total_score - total_deduction = final_score
```

### 3.3 示例

某专题总分 100，提交完整（保底分 60，可扣分总额 40），规则权重 20%，`max_level=4`，本次 `de_level=2`：

```text
guaranteed_score = 60
deductible_score = 100 - 60 = 40
max_points = 20% * 40 = 8
unit_points = 8 / 4 = 2
deducted_points = 2 * 2 = 4
```

若提交不完整，则 `guaranteed_score=0`、`deductible_score=100`，同一规则扣 `10` 分。

若该规则 `status=skipped`，则 `de_level=0`、`deducted_points=0`，不能因基础设施异常扣学生分。

## 4. 模块职责与数据流

```text
下层校验模块
  -> 输出规则事实和可用状态
  -> 评分适配层映射 de_level
  -> 通用公式计算 deducted_points
  -> 评分报告
  -> 评语生成
```

### 4.1 下层模块

下层模块负责确定性事实，例如：

- 文档解析是否成功；
- 缺少哪些章节；
- 哪些格式检查失败；
- 哪些 AST 规则失败；
- 是否完成编译；
- 哪些测试用例失败；
- 语义分析等级是 A、B 还是 C。

下层模块不得把系统异常解释成学生错误。

### 4.2 评分适配层

评分适配层按规则解释事实：

- 选择该规则的 `max_level`；
- 将多个原始事实合并为 `de_level`；
- 判断是正常参与评分还是 `skipped`；
- 保留必要的说明信息，供评分报告和评语使用。

### 4.3 统一状态

新迁移的下层模块统一使用以下状态。尚未迁移的模块可暂时由评分适配层根据旧字段推断，但不能在新契约成熟后继续混用：

| 状态 | 含义 |
|---|---|
| `evaluated` | 模块正常执行，结果可以作为评分事实 |
| `skipped` | 模块结果不可用；不能扣学生分 |

评分报告的状态使用：

| 状态 | 含义 |
|---|---|
| `ok` | 已检查且未扣分 |
| `deducted` | 已检查且产生扣分 |
| `skipped` | 因基础设施或契约异常跳过 |
| `unavailable` | 没有收到该模块结果 |

## 5. 规则定义

下列表格中的“当前实现”描述迁移前或当前代码行为，“目标规则”是后续逐条迁移时应实现的规则。

| 规则 | 当前 `max_level` | 目标 `max_level` | 迁移状态 |
|---|---:|---:|---|
| `format_error` | 3 | 2 | 待迁移 |
| `chapter_missing` | 3 | 3 | 已迁移 |
| `report_code_match` | — | — | 已退出评分（仅展示） |
| `ast_error` | 4 | 4 | 待迁移 |
| `running_no_result` | 1 | 1 | 待迁移 |
| `running_result_error` | 1 | 待决策 | 待决策 |
| `meaning_analysis` | 2 | 2 | 已迁移字段契约 |

### 5.1 `FORMAT_ERROR`

#### 目标事实

只检查以下两类格式问题：

- 行间距是否为 1.25 倍；
- 页码是否为小五号、Times New Roman、靠右。

文件命名不参与评分。若文件在导出或上传阶段已被系统规范化，再检查文件名没有实际意义。

#### 目标等级

`count` 表示“失败的格式检查类型数”，不是错误段落数，也不是错误消息数。

| 失败类型数 `count` | `de_level` |
|---:|---:|
| 0 | 0 |
| 1 | 1 |
| 2 | 2 |

同一类型错误出现多次仍只算一个失败类型。两类格式问题默认严重程度相同。

#### 当前实现差异

- 当前仍校验文件命名；
- 当前 `format_error.count` 是各子检查 `count` 之和；
- 行间距消息可能是多条问题段落的汇总，因此当前 `count` 不是稳定的“失败类型数”；
- 当前 `max_level=3`。

#### 迁移要求

1. 从评分子项中移除文件命名；
2. 文档解析器输出明确的失败检查类型集合；
3. 评分适配层按失败类型数量映射 0/1/2；
4. 行间距和页码的详细消息继续保留用于展示，但不能直接影响等级。

### 5.2 `CHAPTER_MISSING`

#### 目标事实

`missing_chapters` 表示缺失的必要章节集合，`count` 等于缺失章节数量。

当前默认认为“附录”是必要章节，因此完整报告共有六章：

1. 题目与要求；
2. 功能设计；
3. 功能代码；
4. 调试与测试；
5. 总结；
6. 附录。

若未来确认附录不属于必要章节，应同时修改章节配置、本文分档和测试，不能只在评分器中改上限。

#### 目标等级

| 缺失章节数 `count` | `de_level` |
|---:|---:|
| 0 | 0 |
| 1 或 2 | 1 |
| 3 或 4 | 2 |
| 5 或 6 | 3 |

本书分档假设章节之间重要程度相同，但严重程度随缺失章节数非线性增加。

#### 当前实现

- `count` 是复核后的最终缺失章节数，也是评分权威值；
- 映射为 `0 / 1-2 / 3-4 / 5-6` → `de_level` `0 / 1 / 2 / 3`；
- `max_level=3`；
- `missing`、`messages` 只用于展示；与 `count` 不一致时以 `count` 为准；
- 复核后的 `count`、`missing`、`messages`、`review` 都会保留在评分报告中；
- 本次迁移复用现有的 `count`，没有修改文档解析或章节复核模块。

#### 迁移要求

1. 保持 `count` 为最终缺失章节数；
2. 增加 `0 / 1-2 / 3-4 / 5-6` 的分档映射；
3. 将 `max_level` 调整为 3；
4. 保留复核后的 `missing_chapters` 和展示消息。

### 5.3 `AST_ERROR`

#### 目标事实

每个专题有一组预置 AST 规则，每条规则的结果是“满足”或“不满足”。

`failed_rule_count` 表示未满足的不同 AST 规则数量，不是同一规则内部的命中次数。

例如：

- 规则 A 内发现 5 个不符合位置，仍只算规则 A 失败一次；
- 规则 A、B、C 各失败一次，算 3 条失败规则。

#### 目标等级

| 失败规则数 `count` | `de_level` |
|---:|---:|
| 0 | 0 |
| 1 | 1 |
| 2 | 2 |
| 3 | 3 |
| 4 或更多 | 4 |

当前假设所有 AST 顶层规则严重程度相同。子规则内部的命中次数只用于展示，不叠加扣分等级。

#### 当前实现差异

当前日志中 `ast_error.count` 汇总的是各 AST 检查函数返回的次数，可能把同一规则内部的多个命中累加，因此不一定等于失败规则数。

#### 迁移要求

1. 每条 AST 规则输出 `passed`、`failed` 和内部命中详情；
2. 总 `count` 改为失败规则数；
3. 保留每条规则的内部命中信息用于解释；
4. 评分等级按失败规则数映射并限制在 0..4。

### 5.4 `RUNNING_NO_RESULT`

#### 目标事实

该规则描述“能否得到可用运行结果”。必须区分：

- 学生代码编译失败；
- 学生代码运行时崩溃；
- 学生代码超时；
- 测试用例执行异常；
- 沙箱、Docker、镜像、文件读取等基础设施异常。

基础设施异常必须返回 `status=skipped`，不能按学生问题扣分。

#### 无测试用例分支

当前 agent 流程没有可用测试用例时，只能判断是否编译成功：

| 事实 | `de_level` |
|---|---:|
| 编译成功 | 0 |
| 学生代码编译失败 | 1 |
| 系统/沙箱异常 | 跳过评分 |

因此无测试用例时 `max_level=1`，编译失败即扣满该类权重。

#### 有测试用例分支

有测试用例时仍需保留编译失败和基础设施异常的区分。运行崩溃、超时、资源耗尽等是否继续映射到本规则，待沙箱专题确定测试用例来源和失败分类后补齐。

#### 当前实现差异

- 当前 `count` 是一个“事件计数”；
- 编译失败会记 1 次；
- 每个未执行、超时或非零退出的用例会再记 1 次；
- 评分器当前将正数 `count` 一律限制为 1 级；
- `error_message` 非空时跳过评分。

#### 迁移要求

1. 沙箱报告显式输出是否有测试用例、编译状态和执行状态；
2. 无测试用例时只依据学生编译结果映射 0/1；
3. 基础设施错误使用 `status=skipped`，不通过 `count` 推测；
4. 有测试用例后的详细等级在对应需求确定后再实现。

### 5.5 `RUNNING_RESULT_ERROR`

该规则只处理“程序得到可用结果，但输出与预期不一致”的用例。

当前状态：

- 当前 `count` 是输出不匹配的用例数；
- 当前评分器把任意正数限制为 1 级；
- agent 当前没有传入测试用例，因此该规则通常没有实际扣分；
- 是否与 `running_no_result` 共享运行类权重、失败用例数量如何映射为等级，尚未确定。

在无测试用例时，该规则应为 `unavailable` 或不参与扣分，不能因为教师给它配置了权重就假定学生运行错误。

### 5.6 `MEANING_ANALYSIS`

#### 目标事实

语义分析成功时输出：

```json
{
  "status": "evaluated",
  "grade": "meaning_a"
}
```

失败时输出：

```json
{
  "status": "skipped",
  "error_message": "具体原因"
}
```

#### 目标等级

| 等级 | `grade` | `de_level` | 含义 |
|---|---|---:|---|
| A | `meaning_a` | 0 | 逻辑自洽，且与代码/测试反馈一致 |
| B | `meaning_b` | 1 | 报告自身自洽，但与其他模块反馈矛盾 |
| C | `meaning_c` | 2 | 章节之间存在逻辑不自洽 |

`max_level=2`。

#### 当前状态

字段契约已迁移，现有评分适配层按 `grade` 映射等级，不再使用 `count=severity`。

过渡期仍兼容旧 payload：

```json
{
  "count": 1,
  "meaning_b": {
    "count": 1
  }
}
```

新代码不得继续产生旧 payload；旧兼容只用于读取尚未迁移的测试或运行中数据。

无章节内容、LLM 调用失败、返回结果无法识别时均为 `skipped`，不扣学生分。

### 5.7 `REPORT_CODE_MATCH`

#### 当前实现

该规则已退出评分。`doc_parsing` 仍比较报告代码片段与上传源码（只忽略空白、换行和常见全角标点差异），结果保留为展示事实：

- 未完成比对时 `checked=false`；
- `checked=true` 时 `count` 是不一致片段数；
- 评分报告不再包含该规则的 `entries`，也不产生扣分；
- `report["code_consistency"]` 携带 `checked`、`count`、`messages`；
- 评语 prompt 在“【仅供参考，不参与评分】”段落展示，不写成扣分项。

#### 决策

方案 A：删除评分规则，代码一致性只作为展示信息。教师权重、专题 seed 和评分只覆盖 6 条评分规则；`RuleTypeEnum.REPORT_CODE_MATCH` 和数据库旧行保留，不新增动态 `max_level` 或 `total_code_fragment`。

## 6. 当前实现与目标状态

### 已实现

- 通用评分公式已使用 `de_level / max_level`；
- 新增统一评分策略适配层；
- 评分报告包含 `de_level` 和 `max_level`；
- 六条评分规则均有过渡适配；`meaning_analysis` 已改为 `status + grade`，`chapter_missing` 已按分档映射并调整 `max_level=3`；`report_code_match` 已退出评分，只保留展示事实；其余规则分数口径保持不变；
- 报告暂时保留 `count`、`applied`、`max_hits` 兼容字段：
  - `count` 只作展示和诊断；
  - `applied` 与 `de_level` 同步；
  - `max_hits` 与 `max_level` 同步。

### 待迁移

按以下顺序逐条实施：

1. `ast_error`：把 `count` 从内部命中次数改为失败规则数；
2. `format_error`：移除文件名计分，改为失败类型数并调整 `max_level=2`；
3. `running_no_result`：显式区分编译结果和基础设施状态；
4. `running_result_error`：测试用例契约明确后实现；
5. 全部迁移完成后，清理 `count`、`applied`、`max_hits` 中不再需要的兼容语义。

每一条规则迁移都应包含：

- 下层事实字段变更（如果现有事实语义不符合目标契约；`report_code_match` 本次只退出评分，未改 `doc_parsing`）；
- 评分映射调整；
- 评语展示兼容；
- 该规则的边界测试；
- 完整回归测试。

## 7. 不变量

任何规则迁移都必须满足：

1. `0 <= de_level <= max_level`；
2. `status=skipped` 时扣分为 0；
3. 权重为 0 时不产生扣分；
4. `max_level` 不得为 0；
5. 系统异常不能变成学生错误；
6. `count` 的含义必须在该规则内单一且可验证；
7. 逐项扣分之和经最终取整后必须与总分差额一致；
8. 一条规则的迁移不能无意改变其他五条评分规则的得分。

## 8. 测试要求

每条规则至少覆盖：

- 0 级；
- 中间等级；
- 满级；
- 原始值超过 `max_level` 时被限制；
- 权重为 0；
- 正常执行；
- `skipped`；
- 缺少模块结果时的 `unavailable`；
- 报告字段和评语文案。

完整评分还需验证：

- 六条评分规则的排序和完整占位；`report_code_match` 不作为 entry；
- 总分、扣分合计、最终得分之间的一致性；
- 浮点误差不会导致错误扣分；
- 最终得分不会小于 0 或大于 `total_score`；
- 完整提交时最终得分不会低于生效保底分（60），不完整提交时保底不生效；
- 专题总分不大于 60 时创建/更新/批阅都应被拒绝。

## 9. 代码落点

| 职责 | 代码位置 |
|---|---|
| 规则枚举与教师展示信息 | `core/enums/rule_type_enum.py`、`core/rule_types.py` |
| 规则等级策略与 `max_level` | `core/score_policy.py` |
| 通用公式、报告和最终得分 | `core/score.py` |
| 文档格式、章节和报告代码事实 | `core/doc_parsing.py` |
| AST 规则事实 | `core/ast_validation/service.py` |
| 沙箱运行事实 | `core/sandbox/report.py` |
| 语义分析 A/B/C | `core/llm_invoke.py` |
| 评分报告和规则测试 | `tests/score_report_test.py`、`tests/marking_batch_test.py` |

`core/doc_parsing.py` 仍产生报告与代码一致性事实，但只进入 `report["code_consistency"]` 和评语展示，不进入 `score_policy`，也不参与扣分。

修改任一规则时，必须同时检查本文对应章节、事实生产者和评分适配层，避免文档、下层输出和实际扣分出现三套口径。
