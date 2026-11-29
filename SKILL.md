---
name: nanopub-assertion-extractor
description: 科研论文 Nanopublication 断言拆解、证据绑定与结构化导出 Skill。触发短语：nanopublication、nanopub、断言拆解、断言提取、证据绑定、知识结构化、科研断言、把论文结论拆成断言、claim extraction、assertion extraction、evidence binding、阅读14。用途：读取真实论文材料（PDF/文本/图表/表格），把关键结论拆成一条条可独立判定真假的单条断言，逐条绑定最小充分证据片段与原文位置，记录论文/作者/年份/版本/标识符链路，并输出可被下游直接解析的 JSON/NDJSON 结构。边界：只做「断言拆解 + 证据绑定 + 结构化导出」，不做全文翻译、文献综述或泛问答；不预制答案，不伪造缺失数据。
---

# Nanopublication 断言拆解 + 证据绑定 + 结构化导出

**版本：0.4.0。**

## 1. 用途与适用条件

- **输入**：一篇或多篇科研论文材料（真实 PDF、抽取文本、图/表/公式），以及 `/input/case.json`、`/input/task.md`（或 `task.md`）给出的任务说明与 output_contract。
- **任务**：从论文关键结论（摘要/结果/结论/讨论 + 图表）中抽取单条可判定断言，逐条绑定最小充分证据片段与原文位置，记录来源链路，输出机器可读结构。
- **适用**：期刊论文、预印本、会议论文、综述的结果性句子；中英文材料均可（原文英文、断言中文时 `evidence.fragment` 保留原文并注明语言）。
- **不适用/边界**：不生成文献综述式长答案；不回答与材料无关的开放问题；不做摘要翻译。发现材料缺失、冲突、无法解析时诚实标注状态，不补造。

## 2. 突破方向（聚焦声明）

本 Skill 聚焦 **「断言拆解 + 证据绑定 + 结构化导出」** 一个方向做深：

1. 把一段结论拆成 **单条 subject–predicate–object 三元组**，而非整段塞一个字段。
2. 每条断言绑定 **最小充分证据片段** + **可回原文的 locator**（章节/段落/句子/页码/图表/公式/偏移）。
3. 用 **受控词表** 约束关系类型与证据类型，用 **JSON Schema + 校验脚本** 保证下游可直接解析、可自动复核。

本 Skill **不** 实现完整的 Nanopublication 全流程（不含跨文献知识库、推理引擎、联网检索）；范围明确为单篇材料的断言抽取与导出。

## 3. 运行时契约（评测期硬约束）

1. 读 `/input/case.json` 与 `/input/task.md`：取 `case_id`、`output_contract`（及其每个字段的类型/说明）、材料路径与任务要求。
2. **必须读实际材料文件**（PDF/文本/图/表），不能凭文件名或标签猜内容。PDF 无预抽取答案层时用 `pdf-text-tool`/`pdf-render-tool`/`ocr-tool`。
3. 工作目录 `/app/work`（中间草稿）；最终结果与产物放 `/app/output`。
4. 写 `/app/output/result.json`：`case_id` + `output_contract` 的**全部字段** + `assertions_file` + 断言视图 + 诚实状态/来源/不确定性/变更记录（schema 见第 11 节）。信封由 `scripts/assemble_result.py` 生成，不由模型分别撰写 claims/assertions。
5. 写 `/app/output/assertions.json`：**唯一权威完整断言数组**，供下游 `json.load` 直接解析。`result.json` 的 `assertions`/`claims` 默认只存同一组 ID；仅平台契约明确需要完整对象数组时，由组装器从权威文件生成对象视图并做逐值漂移校验。
6. 每次尽早保存诚实的部分成果；`partial` 必须写明局限。执行预算内优先保证两个正式文件有效 JSON；单响应含推理最多 16384 tokens，按第 11.3 节用 NDJSON 分块、脚本组装和原子替换落盘，不在聊天响应中粘贴完整大 JSON。
7. 不得伪造软件状态、科学数据、来源或分数；缺什么写什么。

## 4. 处理流程（按步骤执行）

**Step 0 — 读输入与边界**
读 `/input/case.json` 与 `/input/task.md`。记录 `case_id`、`output_contract`（字段名+类型+要求）、材料清单、任务要点（如要求覆盖哪些章节/图表）。

**Step 1 — 读材料并建立可定位文本**
- 有文本层：用 `pdf-text-tool` 提取，保留页/段落/句子位置，并在 `/app/work/pages.json` 保存逐页原文（可含 paragraphs）；最终校验以它为 `--source`，不能只凭记忆标 verified。PDF 输入还应记录 `pdf_sha256`、`pdf_page_count` 与逐项 `pdf_page`/`pdf_page_index`（或明确 `page_offset`），并在最终校验加 `--pdf source_file=实际.pdf`，防止封面或抽页造成整体页偏移。
- 无文本层（扫描件）：`pdf-render-tool` 渲染页面 → `ocr-tool`，并在 locator 标记 `ocr=true`。
- 图/表：记录图号/表号、caption、数据点/单元格；表格另存 `/app/work/table-cells.json` 单元格级索引（table_id/page/row_key/row_path/header_path/cell_text/offset），locator 填结构化 `table_binding`。可先用 `scripts/build_table_cells.py --strategy auto` 生成候选索引：auto 对每页运行 lines/text，按非空单元格、表头、bbox 与回读质量选候选；`--table-id 页:序号=表编号` 指定某张表。生成器保留 PDF 哈希/物理页、合并父表头、caption/表头锚和 bbox 回读状态；空单元格超过 30%、无有效单元格或无表头时退出 2，不覆盖旧输出。随后必须对照渲染页复核；自动候选不能直接充当人工语义证明。同一表中 `row_key` 重复时必须填写根→叶 `row_path`，如 `["Eukaryotes","Total"]`；`Grand Total` 不继承前一节。`human_review_status` 默认 `pending`；只有真实人工复核者确认行列语义后才填 `confirmed` 并记录 reviewer 与 reviewed_at，Agent 视觉检查不得冒充人工。只有线性行文本而无法证明行列关系时降级 `uncertain` + `table_binding_uncertain`，禁止 verified；pending 本身不等于 uncertain flag。
- PDF 文本层符号腐蚀：`fragment/raw_fragment` 保留原样；实际查看渲染页后才填 `rendered_fragment` + `rendering_verified=true` + `normalization_note` + `render_evidence`，`text_sha256` 只哈希 raw。`render_evidence` 至少含 page、bbox、实际图像路径、图像 SHA-256 与含时区时间，可另附 crop 路径/哈希；相对路径以 result.json 所在目录解析。不得把 `6→±`、`2→–` 等猜改写进 raw。图像哈希证明复核产物未被替换，不自动证明视觉读法正确。
- 数字本地化：原文 `0,7` 可在 statement/object 规范化为 `0.7`，不得写成 `7`；千分位 `1,233,500` 仍按 1233500。`12,500` 这类三位小数逗号/千分位歧义须在 locator 填 `number_locale="decimal_comma"` 或 `"decimal_point"`，不得利用双读法放行错误数值。
- 双栏错序/多语言：先按阅读顺序重建，再定位；定位失败写 note，不硬猜。

**Step 2 — 圈定关键结论区**
优先摘要、结果小节、结论、讨论中的主张句；同时覆盖图/表 caption 与正文引用处。跳过纯方法步骤描述（除非任务要求）。

**Step 3 — 拆解断言**
按第 5 节判据把每个结论句拆成单条断言；填写 `id`/`statement`/`claim_type`/`subject`/`predicate`/`negation`/`object`/`conditions`/`scope`。条件中的样本量、阈值等数值若已由同文件另一条断言核验，用 `condition_refs` 引用其 ID；目标必须存在且为 verified，不得自引用。观点文的作者评价、立场、倡议用一等字段 `claim_type=author_opinion`，不得伪装成 `empirical`。

**Step 4 — 绑定证据**
按第 6、7 节为每条断言找最小充分片段与 locator；区分 direct/indirect；间接推论必须写 `inference_path`。有原文/段落索引时逐条核对 quote 子串、页码、段落和数值；没有可回链原文时只能 `unverified`，并标 `source_unavailable`，禁止 verified/conflict/uncertain 等看似有依据的状态。

**Step 5 — 补来源链路**
填 `source_metadata`（论文/作者/年份/版本/DOI/arXiv/PMID/venue/url）；缺的写 `null` 或 `"unknown"`，不伪造。

**Step 6 — 质量检查与去重合并**
按第 9、10 节逐条检查；填写 `status`、`confidence_basis`、`quality_flags`；合并重复断言并写 `change_records`。

**Step 7 — 导出与校验**
先完成权威 `assertions.json` 或 NDJSON 分块，再用 `scripts/assemble_result.py` 生成 `result.json`；运行 `scripts/validate_result.py --case ... --source ... --pdf ...`（表格断言再加 `--table-index ...`，第 13 节）自检并保存 `evidence_check.json`。`success` 必须同时满足断言状态要求与 `coverage.included/excluded/complete=true`，否则组装器自动降为 `partial`。该命令默认同时执行 result Schema 与逐条 assertion Schema 校验，优先使用 `jsonschema`，未安装时使用随附的标准库 Draft 7 子集校验器；不得用 `--no-schema` 跳过最终检查。修正错误后重新组装，result.json 的 `status` 取 `success/partial/undetermined/refused`。

## 5. 断言拆解判据（拆得细）

**总原则：一条断言 = 一个可独立判定真假的主命题 = 一个主体-关系-客体三元组（可带条件/范围）。**

1. **并列拆**：`A 和 B 都 C`、`X 降低 Y 并升高 Z`、`研究纳入 N1 名 A 与 N2 名 B` → 每个并列项拆成独立断言，共享相同 conditions/scope。
2. **因果链按环节拆**：`X 导致 Y，进而导致 Z` → 拆成 `X causes Y` 与 `Y causes Z` 两条；`X 通过 Y 导致 Z` → `X causes Z`（conditions 记 "经 Y"）或 `Y mediates X→Z`（若有中介证据）。
3. **因果本身是一条断言**：`X 导致 Y` 不要拆成 `X 存在` + `Y 发生` 两条——被判定的是「关系」本身。
4. **比较按比较对象拆**：`X 高于 A 和 B` → `X greater_than A`、`X greater_than B`（A、B 独立时）。
5. **数值/测量按量拆**：每个不同指标、每个不同效应量各一条（保留单位、置信区间、样本量、对照基准）。
6. **方法与结果分离**：`用 ELISA 测得蛋白升高` → `蛋白升高`（has_value/greater_than）+ `用 ELISA 测定`（measured_by），若可分别验证。
7. **保留条件与限定**：人群、剂量、时间窗、模型、对照、显著性水平写入 `conditions`/`scope`，不得剥掉（否则断言过宽 → flag `under_specified`/`over_broad`）。
8. **代词消解**：subject/object 必须是具体名词（"该蛋白"→"蛋白 P53"）；无法消解时 flag `subject_confusion` 并写 note。
9. **否定保留**：`X 不降低 Y` 用 `predicate=causes` 且 `negation=true`，不要硬造反向关系；`无显著差异` 用 `equal_to`（negation=false）。
10. **单句单命题自检**：读完 statement 后问「这句话能否只用一个 真/假 回答？」能 → 合格；需要"一方面…另一方面…"才能判 → 仍需再拆。

## 6. 证据最小充分性判据（对得上）

**最小充分 = 最短的连续原文片段，且去掉其周边上下文后仍足以判定该断言真假。**

- 片段必须能覆盖断言的 **主体 + 关系 + 客体**（或其唯一可解析指代）；数值型断言还必须含 **数值 + 单位/分母 + 比较基准**（如"vs 安慰剂"）。
- **由整段到句**：先取所在段落，再收缩到句子，再收缩到分句；每收缩一次问"还够不够判"，直到再收缩就不够为止。
- **由句到图表**：正文只说"见图 3a"时，证据 = 图 3a caption + 数据点/曲线/标注；locator 写 `figure` + 页码，`confidence_basis.basis=figure_extraction`。
- 多个片段才够支撑（跨图表/跨段落）→ 主片段放 `evidence.fragment`，补充放 `evidence.additional_fragments` + `additional_locators`，flag `cross_figure`，`minimal_sufficient=false`。
- 通过/未通过判定写入 `evidence.minimal_sufficient`（true/false）；取舍理由写 `evidence.note`。

## 7. 直接证据 vs 间接推论

| 类型 | 判定 | 要求 |
|---|---|---|
| `direct` | 片段直接陈述该断言，或与其语义等价的同义表述（含语态/词序变化），无需推理跳跃 | `confidence_basis.basis` 用 direct_quote/direct_paraphrase/figure_extraction/table_extraction |
| `indirect` | 片段陈述的是底层数据或相邻命题，断言需经一步或多步推理得出（如从"清除 ROS 减弱效应 + ROS 单独可复现部分效应"推出"ROS 中介效应"） | `evidence.inference_path` 必填；flag `indirect_inference`；`confidence_basis.basis=indirect_inference`，level 通常 medium/low |

**判据**：把原文片段的原话一字不改地读一遍——它是否已经"说出"了这条断言？说出来了 → direct；需要你补一句"所以/因此/综合可得" → indirect。

## 8. 关系类型受控词表（首选 + 兼容扩展）

完整闭枚举仍见 `controlled-vocabularies.json`；**不要为了少用词而扭曲语义**。抽取先做下列首选映射，只有确实不适用才查扩展词：

- 测量：`has_value`（一个量是多少）、`measured_by`（方法）
- 比较：`greater_than` / `less_than` / `equal_to`（含无显著差异）
- 关联：`correlates_with` / `associated_with`（不得升级为因果）
- 因果：`causes` / `inhibits` / `activates` / `requires`
- 分类与来源：`is_a` / `part_of` / `reported_in`

其余 16 个 predicate 保留为低频/领域扩展，Schema 和校验器继续兼容。`requires` 永远表示 **subject 需要 object**：`反应—requires→ATP`；“ATP 驱动反应”若强调作用则写 `ATP—activates→反应`。`has_value` 只表达明确测量值/估计值/计数，不得吞并比较、升降、因果、方法或显著性命题。

**旧字段兼容映射**（只迁移结构，不改科学语义）：`provenance.claim_type` → 顶层必填 `claim_type`；`evidence.fragment` 继续作为 `raw_fragment` 的等价别名；旧 `claims` 完整对象只能由权威 `assertions.json` 重新组装，不作为第二份手工来源。旧 `requires` 若按相反方向写成“object 需要 subject”，必须交换 subject/object 并记录 change_record，不能靠改名兼容。

## 9. 去重与合并规则（追得回）

1. **归一化键**：`(source_metadata.paper_id/doi, subject 归一化, predicate, negation, object 归一化)` 相同 → 视为同一断言。
2. 同断言多处出现（摘要 vs 结果 vs 结论）→ 合并为一条，所有位置保留：主位置放 `evidence_locator`，其余放 `additional_locators`，flag `merged`，`provenance.merged_from` 记录被合并 id。
3. 条件/范围不同则**不合并**（如"在 db/db 小鼠中" vs "在大鼠中"是两条），把差异写进 conditions。
4. 合并后 `id` 稳定（保留最先出现者），`change_records` 记 `{assertion_id, action:"merge", reason, before, after}`。
5. 归一化只做同义词/大小写/单位同一化，**不改变断言含义**；不确定是否等价时保留两条，note 说明。

## 10. 质量检查（必做，逐条）

| 风险 | 判定 | 处置 |
|---|---|---|
| 断言过宽 | statement 含多个命题、全称量词无范围（"所有/全部/普遍"）、泛化超出论文样本 | flag `over_broad`；status 常为 `uncertain`；收窄 statement 或写清 scope |
| 证据不足 | 片段不含主体/客体/数值，或仅背景句 | flag `insufficient_evidence`；status `uncertain`/`unverified`；不补造 |
| 主体混淆 | 主宾颠倒、张冠李戴、代词未消解 | flag `subject_confusion`；修正后再导出 |
| 来源缺失 | source_metadata 缺作者/年份且无任何标识符 | flag `missing_source`；回材料补；补不到写 `"unknown"` + note |
| 关系类型错误 | 相关写成因果、中介写成直接作用、方向颠倒 | flag `wrong_relation`；改 predicate 并记录 `change_records` |
| 证据位置缺失 | locator 无法回到原文位置 | flag `missing_locator`；用页码/段落/句子/图表补全 |
| 断言与证据冲突 | 证据与断言方向相反 | status=`conflict`；flag `conflict_evidence`；写入 `uncertainty` 与 `change_records` |
| 证据来源互相冲突 | 同一断言在多个来源（摘要 vs 正文/图表）数值或方向不一致 | 不得静默择一；按下方「证据来源冲突的选择规则」显式列出冲突双方并标注 `uncertainty`，flag `conflict_evidence` |
| OCR 不确定 | 片段来自 OCR 且识别存疑 | flag `ocr_uncertain`；`confidence.level=low`；locator `ocr=true` |
| 无原文可核验 | 未读取材料、原文缺失或没有可回链索引 | status=`unverified`；flag `source_unavailable`；不得标 verified/conflict/uncertain |
| 表格行列错绑/不可证 | 只有整行数字、自由 offset，或 row×header 不指向目标 cell | 补 `table_binding` + 单元格索引；补不到 status=`uncertain`、flag `table_binding_uncertain`，禁止 verified |
| 文本层符号腐蚀 | 如文本层 `±→6`、`~→,`、`–→2` | raw/rendered 分存；未视觉复核不得用 rendered 作数值锚；flag `text_layer_corruption` |

**证据来源冲突的选择规则**：同一断言有多个相互冲突的证据来源（如摘要与正文数值不一致、正文与表格不一致）时，必须显式处理，不得静默择一：

1. 显式列出全部冲突证据：所选主证据放 `evidence.fragment`/`evidence_locator`，其余冲突证据逐条放入 `evidence.additional_fragments` + `additional_locators`，并注明出处与数值。
2. 在 `evidence.note`、`confidence_basis.explanation` 与顶层 `uncertainty` 中写明冲突双方（例："摘要与 Table 2 均为 41.8，§6.1 正文为 41.0"）。
3. 选择/并列策略：优先采用「原始测量数据（图/表）」>「结果小节正文」>「摘要」>「结论」；无法判断孰为准时不强行择一，改为并列呈现两值，`statement` 或 `evidence.note` 写明两值，`status=uncertain`，`confidence.level` 降为 medium/low，flag `conflict_evidence`。
4. 若最终断言与某一来源方向相反，仍用 `status=conflict` 并记录冲突双方。

每条断言必须给 `status`（verified/unverified/conflict/uncertain/out_of_scope）与 `confidence_basis`（level + basis + explanation）。**不做无来源的事实陈述。**

校验器另做保守的主/客体英文词元、全称范围与比较方向检查：无关引文风险产生 `W_SUBJECT_NOT_IN_EVIDENCE`/`W_OBJECT_NOT_IN_EVIDENCE`，无证据支撑的全称扩张产生 `E_SCOPE_MISMATCH`，明确相反比较词产生 `E_RELATION_DIRECTION`。这些只是可解释的风险诊断；同一物理行在不同列出现相同非平凡值时另发 `W_TABLE_DUPLICATE_VALUE`，用于发现同步错列，但不断言哪一列错误。`--strict` 会要求处理警告，但跨语言主宾颠倒、精确语义范围和同步伪造的表格索引仍需人工复核，不能由自动 PASS 排除。

## 11. 输出 schema（读得懂）

### 11.1 result.json（生成信封）与唯一权威文件

`/app/output/assertions.json` 是唯一完整实体来源；`/app/output/result.json` 由 `scripts/assemble_result.py` 从它和瘦信封草稿生成。默认只保存 ID：

```json
{
  "case_id": "来自 /input/case.json",
  "<output_contract 每个字段>": "按 case.json 中的类型/说明填写",
  "assertions_file": "assertions.json",
  "assertions_sha256": "权威文件字节的 SHA-256",
  "view_generator": "scripts/assemble_result.py",
  "assertions": ["A-01", "A-02"],
  "claims": ["A-01", "A-02"],
  "status": "success|partial|undetermined|refused",
  "sources": [ { "source_file": "paper.pdf", "source_type": "pdf", "page_count": 15, "locator": "p1-15", "note": null } ],
  "coverage": { "included": ["Abstract", "Results", "Discussion"], "excluded": [], "complete": true },
  "uncertainty": [],
  "change_records": [],
  "note": "整体说明与限制"
}
```

**output_contract 对齐规则**：每个 contract 键都出现在顶层且保持其类型。contract 指定 `claims` 时，默认生成 ID 数组；仅当其 schema 明确为 `items.type=object`（或显式命令行覆盖）时，组装器从权威文件生成完整 claims 对象。`assertions` 同理。两种视图可以形态不同，但各自必须与权威文件的 ID/顺序或完整对象逐值一致；`assertions_sha256` 防止信封指向旧版本。模型不得手工维护第二份数组。无法满足字段时写 `null` 或说明，不伪造。

### 11.2 单条断言（assertion）

完整字段定义见 `field-dictionary.md`；结构约束见 `assertion.schema.json`。核心必填：

- `id`、`statement`（单条、含条件/限定）；必填 `claim_type`（empirical/author_opinion/definition/corollary/hypothesis；旧数据缺省迁移时才补 empirical）
- `subject` / `predicate` / `object`（主体-关系-客体，`predicate` 取受控词表）
- `evidence`：`{fragment, raw_fragment, rendered_fragment, rendering_verified, normalization_note, text_sha256, render_evidence, quote, evidence_type, inference_path, minimal_sufficient, additional_fragments, note}`
- `evidence_locator`：`{source_file, section, paragraph, sentence, pages, figure, table, table_binding, formula, offset, ocr, number_locale, note}`
- `source_metadata`：必填键 `title/authors/year`，并至少一个非空 `paper_id/doi/arxiv_id/pmid/url`
- `confidence_basis`：`{level, basis, explanation}`；`status`；可选 `negation/conditions/condition_refs/scope/quality_flags/additional_locators/provenance`

序列化形态：UTF-8、无 BOM；JSON 不用注释、不用尾逗号、不用 NaN/Infinity；`assertions.json` 为完整断言数组，`result.json` 为脚本生成的 ID/对象视图信封。二者均可 `json.load`。

### 11.3 16384 tokens 预算、分块与增量落盘

1. **先草稿与空分块**：开始抽取即写 `/app/work/result-draft.json`（sources/coverage/contract 其他字段/局限）和空 `/app/work/assertions.ndjson`；先用组装器生成 `status=undetermined` 或显式 `partial` 的正式信封。每完成 1–3 条只追加一条 NDJSON 并校验单行 JSON，不在消息里重复旧断言。
2. **单响应预算**：16384 tokens 包含推理，不把它全用于输出。每次工具调用/响应只处理约 1–3 条断言或一个 2,000–4,000 tokens 的分块；保留至少一半余量给推理、工具返回和修正。长段落先定位后收缩证据，绝不把整页复制进 fragment。
3. **脚本分块合并**：运行 `python /skills/weekly-skill/scripts/assemble_result.py --case /input/case.json --draft /app/work/result-draft.json --ndjson /app/work/assertions.ndjson --authority /app/output/assertions.json --output /app/output/result.json`。脚本流式逐行读取、诊断坏行、检查 ID/内容去重，再生成 claims/assertions 视图；不要让模型合并或复述全量 JSON。
4. **原子化与恢复**：组装器在同目录写临时文件并 `os.replace`；成功后才替换正式文件。中断保留 NDJSON 和上一版有效信封，恢复时重读全部有效行、定位坏行并继续，不重写全文。最后必须另跑源文校验；组装通过不等于真实性通过。
5. **降级而非膨胀**：预算不足时缩小覆盖范围、保留最小充分证据，标 `partial` 并写 coverage/uncertainty；不得为 claims 契约手工再复制一份大数组，也不得以空 `success` 假装完成。平台确实要求对象视图时，接受脚本生成造成的必要体积，并通过 NDJSON 分块避免单响应截断。

## 12. 证据/来源回链规则

断言 → 证据 → 原文位置 → 来源元数据，四层链路必须闭环：

1. 每条断言有 `evidence.fragment` + `evidence_locator`；unverified/out_of_scope 时全部证据字段为空且 note 说明"未定位到"。verified 必须有实际原文索引、非空 basis、实际页码、quote 子串/页码/数值核验通过；补充片段也逐条回链，不能用来藏伪造数值。没有任何可回链原文时只能 unverified。
2. `evidence_locator` 至少含 `source_file`，verified 必须有 `pages` 并尽量给 `section/paragraph/sentence` 或 `figure/table/formula`；页码不得越界，空证据也不能伪报页码。字符 offset 用结构化 page/start/end，表格用 table_binding，自由文本不充当核验。原文索引含段落而 locator 缺段落时产生 `W_PARAGRAPH_MISSING`；含 `paragraphs[].sentences` 时核对句子存在与引文归属，缺句序号产生 `W_SENTENCE_MISSING`。
3. PDF 的 `pages.json`、`result.sources` 与表格索引应共享同一 `pdf_sha256/pdf_page_count`；逐项物理页映射优先于全局 offset。加 `--pdf` 后，校验器读取实际 PDF，核对哈希、页文本相似度和可用的表格 bbox 回读；不加 `--pdf` 时，报告明确 `pdf_authentication.enabled=false`，不得把内部一致当作 PDF 身份已认证。
4. `source_metadata` 必填 `title/authors/year` 键，并至少一个标识符（doi/arxiv_id/pmid/url/paper_id）；缺则 `null`/`["unknown"]` + note，但不伪造。
5. 跨图表的证据用等长、按索引一一对应的 `additional_fragments` + `additional_locators`，不合并成假位置。
6. 表格断言必须回链到单元格索引的 `row_path/row_key × header_path × cell_text × offset`；缺任一绑定证据则降级 uncertain。同一表内重复 row_key 必须给 row_path。caption/表头可在 table-cells.json 的 `anchors` 中保存一次，绑定用 `table_anchor_id` 引用；目标行与 cell_text 仍须留在本条断言证据中。**文本片段+页码相同不能证明行列绑定正确**；即使单元格索引一致，也不能完全证明合并单元格、层次表头、脚注和渲染阅读顺序的语义。`human_review_status=pending/confirmed/rejected` 必须如实披露，confirmed 需真实 reviewer 与 reviewed_at；自动 PASS 不等于人工语义证明。

## 13. 自检工具

`scripts/assemble_result.py` 与 `scripts/validate_result.py` 均为 Python 3 标准库实现；根目录 `validate_assertions.py` 保留为兼容入口：

```bash
# 1) 从 NDJSON 唯一来源组装权威数组和 result 视图（默认 ID）
python /skills/weekly-skill/scripts/assemble_result.py \
  --case /input/case.json --draft /app/work/result-draft.json \
  --ndjson /app/work/assertions.ndjson \
  --authority /app/output/assertions.json --output /app/output/result.json

# 2) result 专用校验：契约字段 + 逐条源文/数值/页码/状态 + 生成视图漂移
python /skills/weekly-skill/scripts/validate_result.py /app/output/result.json \
  --case /input/case.json --source paper.pdf=/app/work/pages.json \
  --pdf paper.pdf=/input/paper.pdf \
  --table-index paper.pdf=/app/work/table-cells.json --strict \
  --report /app/output/evidence_check.json

# 可选：从实际 PDF 生成表格候选索引（需 PyMuPDF；仍须人工复核）
python /skills/weekly-skill/scripts/build_table_cells.py \
  --pdf /input/paper.pdf --source-file paper.pdf --pages 5,7-8 \
  --strategy auto --table-id 5:1=Table2 \
  --output /app/work/table-cells.json

# 独立断言文件仍可用兼容入口；verified 无 --source 会失败
python /skills/weekly-skill/validate_assertions.py /app/output/assertions.json \
  --source paper.pdf=/app/work/pages.json --strict

# 仅用于合成示例的结构检查，不能认证真实 verified
python /skills/weekly-skill/validate_assertions.py \
  /skills/weekly-skill/example-assertions.json --structure-only
```

校验覆盖：结构/词表、result/断言 JSON Schema、契约字段及显式 `array<object>`/`array<string>` 项类型、必填 `claim_type` 与 source_metadata、verified⇒basis 非空、空 success、success 的完整 coverage 与断言状态、重复 ID/内容、主/补充 quote 原文子串、段落缺失/页码边界、结构化字符 offset、statement/subject/object/conditions/scope 数值锚与 `condition_refs`、欧洲小数逗号与千分位、交叉引用 ID 排除、raw 哈希、raw/rendered 分离、前导逗号/±/p 值文本层腐蚀、渲染图像路径/哈希/bbox、表格层次行×表头×cell×offset 绑定、共享表锚双别名、coverage 显式页码、claims/assertions 与权威文件漂移及哈希。`--pdf` 另核对 PDF 身份、物理页文本与表格 bbox。无原文只能 unverified；无法证明表格绑定必须 uncertain。错误有稳定 `E_*` 代码；NDJSON 错误带文件和行号。退出码 0=通过、1=有错误（strict 下 warning 也失败）、2=文件/用法问题。

报告中的 `table_semantics.automatic_semantic_proof`、`render_semantics.automatic_semantic_proof` 与 `text_semantics.automatic_semantic_proof` 恒为 `false`，且 `text_semantics.claim_support_proven=false`；`pdf_authentication` 单独披露是否实际读取 PDF。不要把自动 PASS 写成语义已获完全证明。`result.schema.json` 保留 URN `$id` 且无 `$ref`；`assertion.schema.json` 为兼容旧版 jsonschema 的 URN 解析缺陷而不设 `$id`，仅使用本地 `$ref`，两者均可直接 `jsonschema.validate(instance, schema)`，无需联网或手写 resolver。最终 `validate_result.py` 默认同时校验两类 Schema；标准库回退仅支持捆绑 Schema 使用的 Draft 7 子集，遇到未知关键字会失败而非假通过。

## 14. 异常处理

| 异常 | 识别 | 处置 |
|---|---|---|
| 扫描件无文本层 | `pdf-text-tool` 空/乱码 | `pdf-render-tool` 渲染 → `ocr-tool`；locator `ocr=true`；OCR 存疑 flag `ocr_uncertain`、level=low；OCR 失败则 status=`undetermined`，不编造 |
| 原文无法访问 | 文件缺失/加密/权限受限 | result.status=`undetermined` 或 `refused`；`uncertainty` 说明原因；已提出的候选只能 unverified + `source_unavailable`，不得 verified/conflict/uncertain |
| 表格无法证明行列绑定 | 只有线性整行文本、缺表头或缺单元格索引 | 建 table_binding + table-cells.json；仍无法定位则 assertion.status=`uncertain` + `table_binding_uncertain`，禁止 verified |
| 文本层符号腐蚀 | 如 `±→6`、`~→,`、`–→2` | raw 原样 + 哈希；查看渲染页后填 rendered；未视觉复核则 uncertain，不猜改 |
| 网页/HTML 抓取失败 | HTML 全文抓取只返回 SVG 图片资产、导航页或空正文 | 回退到同一论文的 PDF 文本层（如 arXiv `/pdf/<id>`）；PDF 亦失败则按「原文无法访问」处理；locator 按实际采用的来源填写并在 note 说明回退原因 |
| 证据跨图表 | 单片段不足以支撑 | `additional_fragments`+`additional_locators`；flag `cross_figure`；`minimal_sufficient=false` |
| 断言找不到支撑片段 | 抽出的主张无对应原文数据 | status=`unverified`；fragment=null、evidence_type=null；`uncertainty` 记录；不补造证据 |
| 断言与证据冲突 | 方向相反/数值矛盾 | status=`conflict`；flag `conflict_evidence`；`change_records` 与 `uncertainty` 记录冲突双方 |
| 字段缺失 | case.json/output_contract 缺键、材料缺元数据 | 缺键写 `null`；来源写 `"unknown"` + note；result.json 说明；不伪造 |
| 双栏错序/多语言 | 阅读顺序混乱、中英混杂 | 重建阅读顺序后再定位；片段保留原语言并在 note 说明语言；定位失败写 note |
| 超长文 | 材料过大超出预算 | 优先摘要/结论/图表 caption；`partial` + note 说明覆盖范围 |

## 15. 合成示例

`example-assertions.json` 含 22 条合成断言，演示直接/间接证据、表格绑定、冲突与降级；均非真实论文结论。字段模板见 `field-dictionary.md`，不要在正式案例中复制示例内容。

## 16. 红线与合规

- **不预制答案**：正式案例由平台在评测期提供；本 Skill 只描述方法与规则。
- **不伪造**：不伪造软件状态、科学数据、来源、DOI、评分、轨迹、白板。缺失/冲突/无法判断分别说明。
- **读实际文件**：不凭文件名或标签猜内容；PDF 无答案层，必须解析真实内容。
- **诚实状态**：`status` 只能取受控值；`partial` 写明局限；无法判断不写成事实。

## 17. 资源清单（与 SKILL.md 同目录）

| 文件 | 用途 |
|---|---|
| `assertion.schema.json` | 单条断言 JSON Schema（draft-07），下游可直接校验 |
| `result.schema.json` | 生成信封 Schema（URN `$id`、自包含，无外部相对 `$ref`） |
| `controlled-vocabularies.json` | 机器可读词表（14 个首选 + 16 个兼容扩展 predicate，及证据/状态/质量标记） |
| `controlled-vocabularies.md` | 精简的人工速查与旧字段兼容映射 |
| `field-dictionary.md` | 全字段字典与序列化形态 |
| `example-assertions.json` | 22 条合成示例断言（已标注"示例"） |
| `validate_assertions.py` | 兼容入口：结构 + 原文/段落 + 数值 + 表格绑定校验 |
| `scripts/assemble_result.py` | NDJSON 增量合并、原子写盘、权威文件与 claims/assertions 视图生成 |
| `scripts/validate_result.py` | result 契约、双 Schema、逐条回链校验与 evidence_check.json 报告 |
| `scripts/build_table_cells.py` | 可选 PyMuPDF 表格候选索引生成器；输出必须人工复核 |
| `scripts/schema_fallback.py` | 无 jsonschema 时的标准库 Draft 7 子集校验；不支持即报错 |
| `test_validate_assertions.py`、`tests/` | 明确标注的合成/对抗自测；不冒充官方案例 |

## 18. 完成前自查清单

- [ ] result.json 由 assemble_result.py 生成，含 case_id、output_contract 全部字段、assertions_file 与哈希；claims/assertions 视图无漂移、非手工双写。
- [ ] 每条断言是单条可判定命题，claim_type/subject/predicate/object 齐全，predicate 在受控词表内；观点明确为 author_opinion。
- [ ] 每条 verified 有非空 basis + evidence + source_metadata + 实际页码，且主/补充 quote、页码/段落、数值通过源文校验；无原文全部标 unverified。
- [ ] 表格证据有 table_binding 并通过单元格索引；重复行有 row_path；人工状态如实，pending 没被写成人工确认；无法定位已降 uncertain；raw/rendered/哈希不混值。
- [ ] 欧洲小数逗号没有误删为整数；歧义分隔符已声明 number_locale；渲染核验均附实际图像、页码/bbox、时间与 SHA-256。
- [ ] indirect 有 inference_path；cross_figure 有等长补充片段/位置；unverified/out_of_scope 不虚构证据。
- [ ] 去重/合并写入 change_records；冲突/未报告写入 uncertainty；空断言不得 success。
- [ ] 已运行 scripts/validate_result.py --case ... --source ... --pdf ... --strict（表格加 --table-index）且退出码 0；报告确认双 Schema、PDF 身份/物理页与语义限制均已披露；未用 --structure-only 或 --no-schema 冒充真实论文认证。
