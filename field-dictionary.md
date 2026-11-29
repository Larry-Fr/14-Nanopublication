# 字段字典（Field Dictionary，v0.4.0）

本字典定义 `result.json`、权威 `assertions.json` 与原文/表格索引。受控取值见 `controlled-vocabularies.json`；结构与回链校验见 `validate_assertions.py`。

约定：UTF-8、无 BOM；JSON 不使用注释、尾逗号、NaN/Infinity；未知值写 `null` 或 `"unknown"`，不写空字符串冒充有值；`*` 表示必填。

## 1. 唯一权威来源与顶层信封（result.json）

**`/app/output/assertions.json` 是唯一完整断言实体来源。** `result.json` 由 `scripts/assemble_result.py` 生成，`assertions` 与 contract 的 `claims` 默认只保存同一组 ID。仅平台 schema 明确要求对象数组时，脚本才从权威文件深复制对象视图；模型禁止分别撰写两份。校验器逐值检查视图漂移，并用 `assertions_sha256` 检查信封是否指向旧权威文件。

| 字段 | 类型 | 必填 | 取值/说明 |
|---|---|---|---|
| `case_id` | string | * | 来自 `/input/case.json`，原样回填。 |
| `<output_contract.*>` | 任意 | 按 case.json | 每个键都出现在顶层，类型不变；契约字段是数组时可承载 ID 数组。 |
| `assertions_file` | string | * | 推荐 `"assertions.json"`；相对 result.json 解析。 |
| `assertions_sha256` | string\|null | 推荐 | 权威文件原始字节的 SHA-256，由组装器写入、校验器复核。 |
| `view_generator` | string | 对象视图* | 固定 `scripts/assemble_result.py`；完整对象视图必须带此标记。 |
| `assertions` | array\<string\|object\> | * | 默认 ID；明确对象契约时由脚本生成。顺序/内容与权威文件完全一致。 |
| `claims` | array\<string\|object\> | 按 contract | 同一生成规则；不得由模型另行编写。 |
| `status` | string | * | `success` / `partial` / `undetermined` / `refused`。 |
| `sources` | array\<object\> | * | `source_file`*、`source_type`、`locator`、`page_count`、`text_sha256`、`pdf_sha256`、`pdf_page_count`、`page_offset`、`paragraph_index`、`table_index`、`note`。PDF 哈希与页数须和 pages.json、表格索引及实际 `--pdf` 一致。 |
| `coverage` | object\|null | 否 | `included`/`excluded` 字符串数组与 `complete`；记录跳过范围及原因。显式页码不得同时出现在 included 与 excluded。 |
| `uncertainty` | array\<string\> | * | 未报告、不确定、冲突项说明。 |
| `change_records` | array\<object\> | * | `action`*、`reason`*、`assertion_id`、`before`、`after`。 |
| `note` | string\|null | 否 | 整体说明与限制。 |

`success` 至少一条断言，不得含 `unverified/uncertain/out_of_scope`，且必须有 `coverage.included/excluded` 数组与 `complete=true`；否则用 `partial` 并说明局限，组装器也会自动降级。`conflict` 可以来自成功完成的冲突抽取，但 `uncertainty` 必须写明冲突双方。契约明确 `array<object>` 时，ID 数组会报 `E_CONTRACT_ITEM_TYPE`。

## 2. 断言（Assertion）

| 字段 | 类型 | 必填 | 取值/说明 |
|---|---|---|---|
| `id` | string | * | 唯一稳定 ID，建议 `A-<序号>`。 |
| `statement` | string | * | 单条、含条件/范围的自然语言断言。 |
| `claim_type` | string | * | 一等类型：`empirical` / `author_opinion` / `definition` / `corollary` / `hypothesis`。观点文作者主张必须显式标 `author_opinion`；仅旧数据迁移可给缺失值补 `empirical`。 |
| `subject` | string | * | 主体；代词消解为具体名词。 |
| `predicate` | string | * | 受控关系 ID；`requires` 固定为 subject 需要 object。 |
| `negation` | boolean | 否 | 是否否定，默认 false。 |
| `object` | string | * | 客体。 |
| `conditions` | array\<string\> | 否 | 人群、剂量、时间窗、模型、对照等。 |
| `condition_refs` | array\<string\> | 否 | 条件引用同文件内 verified 断言的 ID；目标证据可锚定条件中的数值，并按目标各证据自己的 `number_locale` 解析。目标必须存在，不得自引用。 |
| `scope` | string\|null | 否 | 适用范围。 |
| `evidence` | object | * | 见第 3 节。 |
| `evidence_locator` | object | * | 见第 4 节。 |
| `additional_locators` | array\<locator\>\|null | 否 | 补充证据位置，与补充片段对应。 |
| `source_metadata` | object | * | 见第 5 节。 |
| `confidence_basis` | object | * | 见第 6 节。 |
| `status` | string | * | `verified` / `unverified` / `conflict` / `uncertain` / `out_of_scope`。 |
| `quality_flags` | array\<string\> | 否 | 受控质量标记；新增 `text_layer_corruption`、`table_binding_uncertain`、`source_unavailable`。 |
| `provenance` | object | 否 | 抽取过程记录；不再用这里代替一等 `claim_type`。 |

## 3. evidence：原值、渲染值与哈希

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `fragment` | string\|null | * | `raw_fragment` 的兼容别名；二者同时出现时逐字相同。无证据为 null。 |
| `raw_fragment` | string\|null | 条件* | 文本层/OCR 原样。使用 `rendered_fragment` 时必填。 |
| `rendered_fragment` | string\|null | 否 | 查看 PDF 渲染页后确认的读法；不冒充文本层子串。 |
| `rendering_verified` | boolean | 条件* | 有 `rendered_fragment` 时必须为 true；只有实际查看页面/图像才可设置。 |
| `normalization_note` | string\|null | 条件* | 明确写原值→渲染值，如 `61.3 → ±1.3`、`,8.7 → ~8.7`。 |
| `text_sha256` | string\|null | 条件* | `raw_fragment`（缺省即 `fragment`）的 **UTF-8 原文** SHA-256，64 位十六进制；使用 rendered 时必填。 |
| `render_evidence` | object\|null | 条件* | `rendering_verified=true` 时必须为对象：`page`、`bbox:[x0,y0,x1,y1]`、`image_path`、`image_sha256`、`rendered_at`；可选 `crop_path+crop_sha256`、`reviewer_type=agent/human`、reviewer、note。路径相对 result.json 解析，时间须含时区。 |
| `quote` | boolean | * | 是否把 raw 作为逐字直接引文使用；true/false 都必须能在指定页原文锚定，false 不允许伪造片段。 |
| `evidence_type` | string\|null | * | `direct` / `indirect`；无支撑为 null。 |
| `inference_path` | string\|null | 条件* | `indirect` 时必填。 |
| `minimal_sufficient` | boolean | * | 主片段是否最小充分；false 且仍 verified 时必须同时有补充片段与位置。 |
| `additional_fragments` | array\<string\> | 否 | 补充原文片段；与 additional_locators 等长、按索引对应，并逐条做源文/页码校验。 |
| `note` | string\|null | 否 | 证据取舍说明。 |

**不混值**：`raw_fragment=",8.7 million (61.3 million SE)"`；经页面视觉复核后，`rendered_fragment="~8.7 million (±1.3 million SE)"`。哈希只覆盖 raw。`statement/object` 可采用渲染后的正确科学读法，但数值锚只有在 `rendering_verified=true` 时才读取 rendered；否则报缺锚，不得拿 `61.3` 的子串冒充 `1.3`。图像路径与 SHA-256 只证明所声明的复核产物存在且字节未变，不自动证明 rendered_fragment 读法正确；`render_semantics.automatic_semantic_proof` 始终为 false。

## 4. evidence_locator 与表格绑定

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `source_file` | string | * | 材料文件名，与 `--source` 的 alias 对齐。 |
| `section` | string\|null | 否 | 章节。 |
| `paragraph` | integer\|null | 否 | 1 起段落序号；有段落索引时校验器同时核对段落。 |
| `sentence` | integer\|null | 否 | 1 起句序号；原文提供 `paragraphs[].sentences` 时核对句子存在与引文归属。 |
| `pages` | array\<int\|string\> | 否 | 1 起页码或 `"3-5"`；必须落在原文索引实际页界内。 |
| `figure` / `table` / `formula` | string\|null | 否 | 图/表/公式编号。 |
| `table_binding` | object\|null | 表格* | 显式表格定位或 `basis=table_extraction` 时必须为对象，见下表。 |
| `offset` | string\|object\|null | 否 | 推荐 `{page,start,end,unit:"char"}`；字符边界与 raw 切片由脚本核对。自由字符串仅作遗留说明，不能充当机器核验。 |
| `ocr` | boolean | 否 | 是否 OCR，默认 false。 |
| `number_locale` | string | 否 | `auto` / `decimal_point` / `decimal_comma`，默认 auto。auto 将 `0,7`、`12,50` 读为小数，将 `1,233,500` 读为千分位；`12,500` 这类三位歧义默认千分位，欧洲三位小数须显式 decimal_comma。 |
| `note` | string\|null | 否 | 位置补充说明。 |

### table_binding

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `table_id` | string | * | 表编号，与表格索引一致。 |
| `row_key` | string | * | 末级行标签，如 `Total`；不是只写“第 4 行”。 |
| `row_path` | array\<string\> | 条件* | 根→叶行标签，如 `["Eukaryotes","Total"]`，末项等于 row_key；同一表内 row_key 对应多行时必填。 |
| `table_anchor_id` | string | 否 | 引用表格索引 `anchors` 中共享的 caption/表头原文，避免每条断言重复；目标行与单元格仍须在本条证据中。 |
| `column_key` | string | * | 末级列头，必须等于 `header_path` 最后一项。 |
| `header_path` | array\<string\> | * | 多级表头根→叶，如 `["Ocean","Predicted"]`。 |
| `cell_text` | string | * | 相交单元格原样文本；必须在证据片段中锚定。 |
| `offset` | object | * | `{row:4,column:5}`，1 起；与表格索引对应。 |
| `binding_note` | string | * | 明确“哪一行 × 哪条表头路径 → 哪个单元格”。 |
| `human_review_status` | string | * | `pending` / `confirmed` / `rejected`；真实人工语义复核状态，默认 pending。 |
| `human_reviewer` | string\|null | 条件* | confirmed 时必填真实人工复核者；Agent 视觉检查不得冒填。 |
| `human_reviewed_at` | string\|null | 条件* | confirmed 时必填含时区 ISO 8601 时间。 |
| `human_review_note` | string\|null | 否 | 遗留歧义、人工确认或拒绝原因。 |

显式 `locator.table`、已有 `table_binding` 或 `basis=table_extraction` 都强制单元格结构，改为 `direct_quote` 不能绕过。statement 仅提到 Table N 时，表脚注/正文引用可用 `direct_quote`，但会产生人工复核警告；若证据是无换行的单行多数值表格行且仍为 verified，则报 `E_TABLE_BINDING_REQUIRED`。`verified` 表格断言还必须提供 `--table-index` 单元格级索引；只有 PDF 线性文本、只有自由 offset、或行列关系不清时，降为 `status=uncertain` + `quality_flags:["table_binding_uncertain"]`，不得 verified。

表格索引形态（运行时中间文件，不是断言全文）：

```json
{
  "source_file": "paper.pdf",
  "anchors": [
    {"anchor_id": "table-2-header", "table_id": "Table 2", "page": 5,
     "fragment": "Species Earth Ocean Catalogued Predicted SE Catalogued Predicted SE"}
  ],
  "cells": [
    {
      "table_id": "Table 2",
      "page": 5,
      "row_key": "Total",
      "row_path": ["Eukaryotes", "Total"],
      "header_path": ["Ocean", "Predicted"],
      "column_key": "Predicted",
      "cell_text": "2,210,000",
      "offset": {"row": 12, "column": 5}
    }
  ]
}
```

校验器要求 `table_id + page + row_path/row_key + header_path + column_key + cell_text + offset` 与索引一致；同一行存在目标数字、甚至文本片段和页码完全相同，都不能证明列绑定正确。索引匹配能拦截“索引中另一个单元格的值被错绑”，row_path 用于区分同名层次行，但仍不能完全证明合并单元格、表头、脚注或阅读顺序的现实语义，因此人工状态必须单独披露，报告始终标 `automatic_semantic_proof=false`。

可用 `python /skills/weekly-skill/scripts/build_table_cells.py --pdf /input/paper.pdf --source-file paper.pdf --pages 5 --strategy auto --table-id 5:1=Table2 --output /app/work/table-cells.json` 生成候选索引。该命令需要可选 PyMuPDF；auto 同时尝试 lines/text 并按非空文本、表头、bbox/回读质量选择，`--table-id` 使用 `页:序号=表编号`。`--header-rows`、`--row-label-columns` 按实际版式指定。输出含 `pdf_sha256/pdf_page_count/page_mappings`、物理页、策略、caption/header 锚及逐格 `bbox_status/bbox_readback`；空文本超过 30%、无有效单元格或无表头时退出 2 且不覆盖旧文件。自动输出全部标为 candidate/needs_review；合并单元格、空表头与分节行必须对照渲染页修订，不能直接作为人工确认。

## 5. source_metadata（来源链路）

`title`、`authors`、`year` 为必填键；`authors` 至少一项（未知用 `["unknown"]`），`year` 无法取得时为 null；`paper_id/doi/arxiv_id/pmid/url` 至少一项为非空字符串。其余 `version/venue/note` 可缺省或 null。不得伪造标识符。

## 6. confidence_basis 与状态约束

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `level` | string | * | `high` / `medium` / `low`。 |
| `basis` | string\|null | * | `direct_quote` / `direct_paraphrase` / `indirect_inference` / `figure_extraction` / `table_extraction` / `author_stated` / `multiple_consistent`；无支撑为 null。 |
| `explanation` | string\|null | 否 | 换算、OCR、视觉复核、推理链等。 |

- `verified ⇒ basis != null + 有证据 + 有可回链原文 + 实际页码`；没有任何可回链原文时只能 `unverified`（不能改标 uncertain/conflict 来绕过）。
- `unverified/out_of_scope ⇒ fragment=null、evidence_type=null、basis=null`。
- `direct_quote ⇒ quote=true`；`direct_paraphrase` 描述 statement 的改写方式，不豁免 raw 原文回链。
- 缺原文/索引时，`--structure-only` 只能查结构和断言内部数值一致性，不能认证 verified。

## 7. 原文/段落索引与序列化

`--source paper.pdf=pages.json` 接受：

1. 逐页字符串数组（页码为数组序号，1 起）；
2. `{"source_file":"paper.pdf","pages":[{"page":1,"text":"...","paragraphs":[{"paragraph":1,"text":"...","sentences":[{"sentence":1,"text":"..."}]}]}]}`；
3. `{"pages":["第1页文本","第2页文本"]}`；
4. 纯文本（换页符 `\f` 分页；无换页符则为 1 页）。

PDF 输入建议用对象形式，并在顶层填写 `pdf_sha256`、`pdf_page_count`；每页用 `pdf_page`（1 起）或 `pdf_page_index`（0 起）记录物理页，只有全局固定偏移时才用 `page_offset`，逐页字符串数组同样应用该偏移。表格单元格若含 `physical_page/pdf_page_index`，直接按物理页回读，不重复应用逻辑页偏移。最终加 `--pdf source_file=实际.pdf` 后，校验器读取实际 PDF 并比对哈希、页数、逐页文本相似度及可用表格 bbox；一侧文本为空而另一侧非空会报错。没有 `--pdf` 时，`evidence_check.json` 的 `pdf_authentication.enabled=false`，不能声称已认证 PDF 身份。

多来源时每个 `--source` 必须显式写 `source_file=路径`。最终 `assertions.json` 是完整对象数组，`result.json` 是脚本生成的 ID/对象视图信封，二者均可用 `json.load`。NDJSON 仅作 `/app/work` 分块中间格式或可选下游导出，不替代两个正式文件；`scripts/assemble_result.py` 负责增量合并与原子落盘，`scripts/validate_result.py` 负责最终认证。

## 8. Schema、覆盖范围与状态一致性

`scripts/validate_result.py` 默认加载同目录的 `result.schema.json` 与 `assertion.schema.json`。assertion Schema 不设置 URN `$id`，以避免旧版 jsonschema 对 URN 与本地 `$ref` 组合的互操作故障。优先使用 `jsonschema.Draft7Validator`；未安装时使用 `scripts/schema_fallback.py`，后者只支持捆绑 Schema 实际使用的 Draft 7 子集，遇到未知校验关键字会报错。最终检查不得使用 `--no-schema`。

`coverage.included/excluded` 若使用 `p5`、`pages 3-5` 等显式页码，校验器会与主/补充 locator 页交叉检查；只写章节名时不臆测页码映射。`table_binding_uncertain` 表示确实无法可靠绑定，不得与 `status=verified` 同用；人工 `pending` 是独立披露状态，不自动等于该质量标记。

数值扫描覆盖 statement、subject、object、scope 与 conditions；`D-01` 等交叉引用不当作测量值。条件数值可来自 `condition_refs` 指向的 verified 断言，或其他已回链的补充证据。`W_SUBJECT_NOT_IN_EVIDENCE`、`W_OBJECT_NOT_IN_EVIDENCE`、`E_SCOPE_MISMATCH` 与 `E_RELATION_DIRECTION` 是保守词法风险诊断，不是完整语义证明；同一行不同列的非平凡重复值触发 `W_TABLE_DUPLICATE_VALUE`，要求对照 PDF。`text_semantics.claim_support_proven` 恒为 false，跨语言主宾反转及无 bbox/人工证据的同步表格篡改仍需人工复核。
