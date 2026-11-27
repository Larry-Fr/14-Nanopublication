# 受控词表速查（Controlled Vocabularies）

机器可读版：`controlled-vocabularies.json`（v0.3.0，抽取取值与脚本校验均以该文件为准）。本文件为人工速查。

**先用首选 14 个，再查兼容扩展 16 个**：`has_value` `measured_by` `greater_than` `less_than` `equal_to` `correlates_with` `associated_with` `causes` `inhibits` `activates` `requires` `is_a` `part_of` `reported_in`。首选只是减少犹豫，不允许为少用词而扭曲语义；其余词继续受 Schema 支持。

旧字段兼容：`provenance.claim_type` → 顶层必填 `claim_type`；`fragment` 继续等价于 `raw_fragment`；`claims` 由权威断言文件脚本生成。旧 `requires` 方向若写反，必须交换主客体并记录变更，不能保留错误方向。

## 1. 关系类型 predicate（30 个，闭合枚举）

### 归属/分类
| id | 含义 | 方向（subject → object） |
|---|---|---|
| is_a | 属于/是…的一种 | subject 是 object 的实例/子类 |
| part_of | 是…的组成部分 | subject 是 object 的一部分 |
| composed_of | 由…构成 | subject 由 object 构成 |
| has_property | 具有…性质 | subject 具有 object 描述的性质 |
| has_role | 承担…角色 | subject 承担 object 的角色/功能 |

### 存在/识别
| id | 含义 | 方向 |
|---|---|---|
| exists | 存在 | subject（实体/现象/差异）被报告存在 |
| identified_as | 被鉴定/识别为 | subject 被识别为 object |
| expresses | 表达 | subject 表达 object 分子/标志物 |

### 比较
| id | 含义 | 方向 |
|---|---|---|
| greater_than | 大于/高于 | subject > object（含对照/基线） |
| less_than | 小于/低于 | subject < object |
| equal_to | 相等/无显著差异 | subject 与 object 无显著差异 |
| different_from | 与…存在差异 | subject 与 object 有差异（未指明方向） |
| similar_to | 与…相似 | subject 与 object 相似 |

### 关联（非因果）
| id | 含义 | 方向 |
|---|---|---|
| correlates_with | 与…相关 | subject 与 object 统计相关 |
| associated_with | 与…存在关联 | subject 与 object 存在关联/共现 |

> 关键判据：原文只说「相关/关联」用 correlates_with/associated_with；原文给出「导致/抑制/激活」等因果方向才用因果组，不得把相关写成因果（否则 flag `wrong_relation`）。

### 因果/作用
| id | 含义 | 方向 |
|---|---|---|
| causes | 导致/促进/增加 | subject → object 正向因果 |
| inhibits | 抑制/降低/减少 | subject → object 负向因果 |
| activates | 激活/上调 | subject → object 正向调控 |
| mediates | 中介 | subject 中介第三方 → object 的效应 |
| predicts | 预测/预示 | subject 预测 object |
| requires | 需要/依赖 | subject 需要 object |

> mediates 需要中介分析证据；否则降级为 associated_with 并在 note 说明。

> `requires` 固定为“subject 需要 object”：X 需要 Y → `X—requires→Y`。“ATP 是反应所需条件”仍是 `反应—requires→ATP`；若原文是“ATP 驱动反应”并强调因果作用，则用 `ATP—activates→反应`。

### 数量/测量
| id | 含义 | 方向 |
|---|---|---|
| has_value | 测量值为 | subject 的明确测量值/估计值/计数/效应量 = object（含数值及单位/分母/区间） |
| measured_by | 由…测得 | subject 由 object 方法测得 |
| observed_in | 在…中观察到 | subject 在 object 模型/条件/人群中被观察到 |

> `has_value` 只回答“一个量是多少”，不是通用兜底：高/低于用 `greater_than`/`less_than`，降低/导致用 `inhibits`/`causes`，测量方法用 `measured_by`，相关用 `correlates_with`，无显著差异用 `equal_to`。复合句先拆，不得把比较、因果、方法混进 `has_value`。

### 过程/时序
| id | 含义 | 方向 |
|---|---|---|
| precedes | 先于 | subject 先于 object |
| follows | 后于 | subject 后于 object |
| occurs_during | 发生在…期间 | subject 发生在 object 期间 |
| converts_to | 转化为 | subject 转化为 object |

### 出处/来源
| id | 含义 | 方向 |
|---|---|---|
| reported_in | 报告于 | subject 报告于 object 文献/章节 |
| derived_from | 源自/推导自 | subject 由 object 推导而来 |

## 2. claim_type（断言类型，一等字段）

| id | 含义 |
|---|---|
| empirical | 数据/实验/观察/分析支持的实证断言（新结果必填；仅旧数据迁移可缺省补值） |
| author_opinion | 作者观点、评价、立场或倡议；观点文不得伪装成实证事实 |
| definition | 术语、分类或概念定义 |
| corollary | 由前提经显式推理得到的推论 |
| hypothesis | 尚待检验的假说、预测或可能性主张 |

## 3. evidence_type（证据类型）

| id | 含义 |
|---|---|
| direct | 片段直接陈述断言或语义等价 |
| indirect | 片段陈述底层数据/相邻命题，断言经显式推理链得出（必须填 inference_path） |

## 4. confidence level（置信度）

| id | 含义 |
|---|---|
| high | 原文直接陈述且主体/数值/方向一致 |
| medium | 直接但为复述、需数值换算、或短推理链 |
| low | 证据缺失/部分支持/跨图表拼接/OCR 不确定/长推理链 |

## 5. confidence basis（置信依据）

| id | 含义 |
|---|---|
| direct_quote | 原文直接引用 |
| direct_paraphrase | 同义改写 |
| indirect_inference | 间接推理 |
| figure_extraction | 图表数据点/曲线/标注 |
| table_extraction | 表格单元格 |
| author_stated | 作者在摘要/结论的明确声称 |
| multiple_consistent | 多处证据一致 |

> `basis` 为 `null` 表示无支撑依据（status=unverified/out_of_scope 时使用）。

## 6. assertion status（断言状态）

| id | 含义 |
|---|---|
| verified | 断言与证据一致，可判定为真（相对原文） |
| unverified | 未找到支撑片段 |
| conflict | 断言与证据冲突 |
| uncertain | 证据部分支持/不足以判定 |
| out_of_scope | 超出材料范围 |

## 7. result status（整体状态）

`success` / `partial` / `undetermined` / `refused`

## 8. quality_flags（质量标记）

| id | 含义 |
|---|---|
| over_broad | 断言过宽 |
| under_specified | 条件/范围/单位缺失 |
| insufficient_evidence | 证据不足 |
| subject_confusion | 主体混淆 |
| wrong_relation | 关系类型错误 |
| missing_source | 来源缺失 |
| missing_locator | 证据位置缺失 |
| conflict_evidence | 断言与证据冲突 |
| ocr_uncertain | OCR 不确定 |
| merged | 由重复断言合并 |
| cross_figure | 证据跨图表/段落 |
| indirect_inference | 间接推论标记 |
| text_layer_corruption | 文本层符号腐蚀，raw/rendered 分存并附可审计图像证据 |
| table_binding_uncertain | 表格行列无法可靠绑定，禁止 verified |
| source_unavailable | 无可回链原文/段落索引，只能 unverified，禁止其他有依据状态 |

## 9. 表格人工复核状态（不属于 predicate）

`table_binding.human_review_status` 取 `pending` / `confirmed` / `rejected`。`confirmed` 必须填写真实 `human_reviewer` 与含时区的 `human_reviewed_at`；Agent 视觉检查只能写 note，不能冒充人工。自动索引一致仍不能完全证明表格语义，pending 必须保留在验证报告中。`table_binding_uncertain` 只表示确实无法可靠绑定，禁止与 verified 同用；pending 本身不等于该标记。
