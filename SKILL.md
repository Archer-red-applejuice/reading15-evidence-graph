---
name: reading15-evidence-graph
description: Build and incrementally update an evidence-bound knowledge graph from two independent JATS JSON/XML papers, safely align aliases without merging paper-specific instances, deterministically verify paragraph quotes, and execute structured graph queries. Use for literature knowledge graph construction with corpus-manifest.json, material.json, primary-material.json and secondary-material.json.
---

# Reading15 · 证据绑定的双论文知识图谱

## 目标与硬边界

把**两篇独立论文**变成可查询、可回查、可增量更新的图谱。脚本只使用 Python 3 标准库，不联网，不抽取 PDF。

- 事实依据是 `/input/corpus-manifest.json`、`material.json`、`primary-material.json`、`secondary-material.json` 及可选 publisher XML 等实际 JATS JSON/XML。递归发现，不假设 JSON 的某一层固定结构。
- 根 `case.json` 的 `DOI/title/authors` **只属于第一篇（primary）**，不得复制给 secondary。每篇只采用自己的内嵌元数据或 manifest 中按 `source_id`、DOI、文件、role 匹配的记录。
- 定位只能写组织方 JATS `paragraph_id`，不能编造 PDF 页码。本输入没有 PDF 页码；行内公式可能已线性化，可用原 publisher XML 核对。
- 每个实质节点和边至少一条证据：`source_id + paragraph_id + verbatim quote`。quote 是该源该段的原文短引；程序仅做 NFKC、空白和换行断词规范化后检查子串，**不跨段、不跨源、不语义修复**。失败保留 `verified:false`，不能改成通过。
- 关系方向统一为 `subject_to_object`。`relation`、宾语、条件和 `assertion` 必须能由 quote 支持。共现不是关系；作者自己的实验、对他人工作的转述、推测分别标为 `author_reported`、`reported_by_others`、`speculative`。
- 通用 `concept` 可在有依据时跨篇对齐。`physical_sample`、`model_instance`、`dataset`、`condition`、`numerical_result/result`、`experiment/specimen` 等论文特定对象不得因同名跨篇合并；不同条件和数值结果也不得拼成同一结论。

## 少请求执行流程（900 秒内）

工作目录只用 `/app/work`，最终 editable/text artifacts 放 `/app/output`。设：

```bash
KG=/skills/weekly-skill/scripts/kg_pipeline.py
mkdir -p /app/work /app/output
```

### 1. 先 prepare，立即留下诚实骨架

```bash
python3 "$KG" prepare --case /input/case.json --work /app/work || true
```

依次读 `/app/work/prepare.json`、`papers.json`、`reading_digest.md`；必要时用 `evidence.jsonl` 查完整段落。prepare 会先落盘骨架，即使材料缺失/JSON 不可读也有 `status`、`warnings`、`contract_fields` 和空 sources。不要因返回码 3 停止交付。

`papers.json` 中每条记录独立保留 `source_id/role/title/doi/authors/files/input_sha256`，以及 manifest 提供时的 `source_hash/license`；`input_sha256` 是本次文件计算值，不冒充 manifest 的来源哈希。digest 的 `[source_id / paragraph_id / section]` 是唯一合法证据定位形式，不是页码。

### 2. 模型只写一个 `/app/work/graph_draft.json`

阅读两篇材料后按下方 schema 抽取。无材料或时间不足时至少写：

```json
{"nodes":[],"edges":[],"queries":[],"status":"blocked","uncertainty":["未恢复可用论文正文；未生成科研实体或关系"]}
```

不要批量凭发现名造节点；先保证证据，再扩展。节点/边采用稳定 draft 引用，实际 `N0001/E0001` 由脚本分配。schema 的机器可读版本见 `schema/graph-draft.schema.json`。

```json
{
  "case_id": "可选；默认 case/prepare",
  "status": "complete|partial|blocked",
  "nodes": [
    {
      "draft_id": "n_method",
      "label": "原文首选名称",
      "entity_type": "researcher|material|method|task|metric|finding|concept|physical_sample|model_instance|dataset|condition|numerical_result",
      "scope": "concept 或 physical_sample/model_instance/dataset/condition/result 等",
      "canonical_form": "可选，用于已经证明同一概念的规范名",
      "aliases": ["同一节点的原文别名"],
      "surface_forms": [{"form":"逐篇原文表面形式","source_id":"source-primary","paragraph_id":"p-1"}],
      "attributes": {"可选":"仅原文支持的信息；不覆盖 evidence"},
      "evidence": [{"source_id":"source-primary","paragraph_id":"p-1","quote":"verbatim short quote"}]
    }
  ],
  "edges": [
    {
      "draft_id": "e_1",
      "subject": "n_method",
      "relation": "uses|compares|outperforms|supports|contradicts|measures|evaluates_on|reports|other_exact_type",
      "object": "n_task",
      "direction": "subject_to_object",
      "conditions": [{"text":"原文限定条件，无则空数组"}],
      "assertion": "author_reported|reported_by_others|speculative",
      "evidence": [{"source_id":"source-primary","paragraph_id":"p-2","quote":"quote explicitly supporting this directed relation and condition"}]
    }
  ],
  "merge_decisions": [
    {"decision_id":"m1","candidates":["n_full_name","n_abbrev"],"basis":"原文括号全称/缩写定义或等价定义；不能只写同名","confidence":"high|medium|low","decision":"merge|non_merge"}
  ],
  "non_merge": [
    {"candidates":["n_sample_a","n_sample_b"],"basis":"同名但属于不同论文的物理样品；保留冲突/来源范围","confidence":"high"}
  ],
  "conflicts": [
    {"nodes_or_edges":["e_a","e_b"],"kind":"source_conflict|condition_mismatch|different_value|identity_conflict","description":"保留双方，不择一覆盖"}
  ],
  "queries": [
    {"query_id":"q1","description":"Find a named method","type":"node","parameters":{"label":"method name"}},
    {"query_id":"q2","description":"Find all uses relations","type":"relation","parameters":{"relation":"uses"}},
    {"query_id":"q3","description":"Inspect the method neighborhood","type":"neighbors","parameters":{"node_id":"N0001","hops":1,"direction":"any"}}
  ],
  "uncertainty": ["未报告、身份不确定、源内冲突、材料缺失等"],
  "change_log": ["本次模型抽取范围；不得编造 benchmark 分数"]
}
```

字段要求：

- **surface forms**：逐源保留原文实际写法，不能只留下规范名。节点 aliases 只放确有同一对象依据的形式。节点自身 evidence 必须证明实体真实出现；surface form 的具体来源不能由另一篇代替。
- **merge decisions**：脚本只应用显式 `decision=merge` 且有非“同名”依据的候选。记录 candidates、basis、confidence、decision；拒绝原因自动落盘。默认不跨源合并。另用 `non_merge/conflicts` 记录同名不同对象、条件/数值/方向冲突。
- **边**：`subject/object` 只能引用本 draft 的 `draft_id`，增量 delta 也可引用 previous 的稳定 `Nxxxx`。方向由模型按语义放对主宾；不能写 `direction=reverse` 让脚本猜。缺 evidence、主宾悬空、assertion 非枚举都会使核验失败。
- **不确定性**：未报告不可填常识值。源内不同数值、实验条件和推测必须分别保留，冲突不能被多数票覆盖。

### 3. finalize：机器核验并真实执行查询

```bash
python3 "$KG" finalize \
  --case /input/case.json --work /app/work \
  --draft /app/work/graph_draft.json --output /app/output || true
python3 "$KG" verify --result /app/output/result.json || true
```

模型列出的查询会被脚本实际执行；不足 3 个时自动补足 node/relation/neighbors 查询。`queries.json` 每项含 `executed:true`、实际参数、状态、结果子图及节点/边 evidence；无匹配如实为 `no_results`。查询类型：

| type | parameters | 行为 |
|---|---|---|
| `node` | `node_id` 或 `label/name/query` | ID/名称/别名匹配及关联边 |
| `relation` | `relation`，可选 `subject/object` | 按有向关系过滤 |
| `neighbors` | `node_id` 或 `label`，`hops=1..6`，`direction=any/in/out` | 多跳邻居子图 |
| `path` | `from/to`（ID 或名称），`max_hops<=8`，`directed` | 枚举简单路径，找不到时 `no_path:true` |
| `evidence` | `target_id=Nxxxx/Exxxx` | 回查指定节点或边的完整证据 |

### 4. 加入第二篇的增量更新

已有第一篇 `/app/output/graph.json` 后，把先前图复制到可保留的位置（例如 `/app/work/previous_graph.json`），prepare 新语料。draft 可以重新包含两篇，也可以只含新增节点/边，然后：

```bash
cp /app/output/graph.json /app/work/previous_graph.json
python3 "$KG" finalize --case /input/case.json --work /app/work \
  --draft /app/work/graph_draft.json --previous /app/work/previous_graph.json \
  --output /app/output || true
```

脚本按 `stable_key` 复用旧 ID，不匹配则只递增分配，不重编号；旧 evidence 会重新核验。输出 `graph.incremental` 的 `added_nodes/added_edges/merged/retained_nodes/retained_edges/conflicting` 和 change log。相同名称但无显式 merge 的新论文概念不会仅凭 stable key 吞并旧节点；具体样品/实例始终带 source scope。

### 5. 可独立重跑查询，不需要模型或 prepare

```bash
python3 "$KG" query --graph /app/output/graph.json \
  --queries /app/work/my_queries.json --output /app/output/queries.json
```

`my_queries.json` 可为查询数组、`{"queries":[...]}` 或单查询对象。注意独立重跑会重写 queries.json，但 graph.json 内保留 finalize 时的查询记录；若需同步，以本次 queries.json 为准并在 change_log 说明。

## 输出合同与交付文件

`result.json` 必有 `case_id,status,main_result(=graph),sources,uncertainty,change_log,verification,output_contract`。case 中 `output_contract.required/fields/properties` 或字段键声明的**未知字段由 draft 同名原值透传**；未提供的显式置 `null` 并记 uncertainty，不用伪值补齐。`contract_check` 和 `verification.contract_covered` 记录覆盖情况。

每次 finalize 输出：

- `result.json`：完整合同结果；主结果就是 graph 对象。
- `graph.json`：节点、边、来源、merge/non_merge/conflicts、增量记录和已执行查询。
- `nodes.csv` / `edges.csv`：可导入表格；复杂字段为 JSON 字符串。
- `queries.json`：至少三个实际执行结果及 evidence 子图。
- `graph.graphml`：标准文本 XML，有向边，evidence 以 JSON data 属性保留。
- `notes.md`：人读来源、对齐、查询、不确定性、变更视图。
- `verification.json`：统计、每条失败 evidence 的 owner/source/paragraph/reason、合同检查。
- `SKILL.md`：运行输出根的本 Skill 副本，供复核流程。

`status=blocked` 表示无可用正文；`partial` 表示材料、证据、合同或结构核验未全通过。程序返回码：0 全部通过，2 draft/核验/合同问题，3 无可用材料。不要用 `|| true` 后的 shell 成功冒充内容通过；必须读 `verification.json`。

## 限制、异常与自查

- JSON 结构差异通过递归 JATS 段落发现处理；完全缺 ID 时会给 `generated-*` 并明确 `id_origin=generated-not-organizer`，不能伪称组织方 ID。
- aggregate 与 standalone/JSON/XML 重复段落按 source+paragraph+规范化全文去重。同段 ID 文本不一致会警告，不会拿别段 quote 硬配。
- 缺 hash/license 保留 `null`；只有文件 SHA-256 时也明确叫 `input_sha256`。
- 图像像素、补充附件、底层实验/临床数据不提供，不能反推数值。authoritative metadata 不完整时明确报告。
- 自查最低线：两篇独立 source；所有实质项至少一条 verified evidence；错误 source/paragraph/quote 不通过；至少三查询实际运行；旧 ID 不变；合同字段全存在；merge 与 non_merge/conflict 有依据。
- 本地测试见包外 `reading15/local_test`（开发环境），提交包内 `examples/synthetic` 仅是**明确标注的虚构接口示例**，不是正式案例、真实科研结果或预写答案。
