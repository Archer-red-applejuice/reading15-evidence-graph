# Reading15 Evidence Graph Skill

Public source: <https://github.com/Archer-red-applejuice/reading15-evidence-graph>.

A standalone, standard-library-only Python Skill for turning **two independent JATS JSON/XML papers** into an evidence-bound, queryable and incrementally updatable knowledge graph. It does not read PDFs and never invents PDF page numbers.

## Requirements and installation

- Python 3.8+ (no third-party packages, no network credentials, no system services).
- Copy the whole directory; the entry point is `scripts/kg_pipeline.py` and the agent instructions are `SKILL.md`.
- Bundle is UTF-8 text only. Runtime CSV/GraphML/JSON/Markdown artifacts are also text.
- Input is the actual `/input` directory, normally including `case.json`, `corpus-manifest.json`, `material.json`, `primary-material.json`, `secondary-material.json`, and optional publisher XML. Standalone originals take precedence over aggregate duplicates.

## Quick start

```bash
python3 scripts/kg_pipeline.py prepare --case /input/case.json --work /app/work
# Agent reads work/reading_digest.md and writes /app/work/graph_draft.json.
python3 scripts/kg_pipeline.py finalize \
  --case /input/case.json --work /app/work \
  --draft /app/work/graph_draft.json --output /app/output
python3 scripts/kg_pipeline.py verify --result /app/output/result.json
```

`prepare` returns 3 when fewer than two papers (or no paper) are recovered, but leaves `prepare.json`, `papers.json`, `evidence.jsonl`, and `reading_digest.md` skeletons. `finalize` returns 2 on bad quotes, unsupported substantive items, bad endpoints/direction/assertion, or missing output-contract values; it still writes honest artifacts. `verify` returns 0 only when all mechanical checks pass.

For a one-command interface smoke test using the explicitly fictional example:

```bash
TMP="$(mktemp -d)"
python3 scripts/kg_pipeline.py prepare \
  --case examples/synthetic/case.json --work "$TMP/work"
cp examples/synthetic/graph_draft.json "$TMP/work/graph_draft.json"
python3 scripts/kg_pipeline.py finalize \
  --case examples/synthetic/case.json --work "$TMP/work" \
  --draft "$TMP/work/graph_draft.json" --output "$TMP/output"
python3 scripts/kg_pipeline.py query --graph "$TMP/output/graph.json" \
  --queries examples/synthetic/queries.json --output "$TMP/output/rerun_queries.json"
```

# Synthetic / 虚构示例

Everything under `examples/synthetic/` is fabricated solely to demonstrate interfaces. Names such as “Toy Alloy A” and its numerical values are **not real scientific claims**, not an official test case, and not prepared answers.

## Method and safety properties

1. **Recursive preparation**: discovers nested JATS-like paragraph objects and publisher XML `<p id=...>` while retaining section context. Each paper gets an independent `source_id`; primary-only root metadata is never inherited by secondary. Manifest hashes/licenses stay distinct from computed `input_sha256`.
2. **Strict evidence verification**: quotes are checked only in their declared `(source_id, paragraph_id)` after NFKC, whitespace and line-break-hyphen normalization. No fuzzy semantic repair, cross-paragraph search or cross-source fallback is permitted.
3. **Controlled alignment**: only explicit, justified merge decisions apply. Same text is not sufficient. Cross-source physical samples, model instances, datasets, conditions and result instances are protected from merging. Surface forms and independent evidence remain attached.
4. **Directed assertions**: all exported edges are `subject_to_object`, with separately checked relation, conditions and `author_reported | reported_by_others | speculative` assertion. The program verifies textual anchors, not scientific truth; the agent must ensure semantic adequacy of quotes.
5. **Stable increments**: `--previous previous_graph.json` supports both full two-paper drafts and delta drafts. Matching stable keys reuse old IDs, new IDs increase monotonically, and unmatched old objects remain available for verification. Added/merged/retained/conflicting records are exported.
6. **Real queries**: node, relation, neighbors, path and evidence-backlookup query types produce result subgraphs with evidence. Empty results are `no_results`, not fabricated matches.

## Files

| File | Purpose |
|---|---|
| `SKILL.md` | Agent procedure, complete draft schema, query and incremental instructions |
| `scripts/kg_pipeline.py` | `prepare`, `finalize`, `query`, `verify` commands |
| `schema/graph-draft.schema.json` | JSON Schema for the model draft |
| `examples/synthetic/*` | Clearly fictional minimal runnable input/draft/query demonstration |

## Outputs

`result.json`, `graph.json`, `nodes.csv`, `edges.csv`, `queries.json`, `graph.graphml`, `notes.md`, `verification.json`, and a runtime `SKILL.md` copy. Unknown fields declared by `output_contract` are passed through from same-named draft keys; missing ones become explicit `null` plus uncertainty.

## Scope and limitations

- Mechanical verification proves that a quote occurs at its declared textual anchor, **not** that it semantically supports every model assertion. This remains an agent/human review responsibility; use quotes that explicitly contain the entity identity or directed relation and conditions.
- The recursive reader targets JATS JSON/XML representation variations, not arbitrary proprietary schemas. Paragraphs without IDs receive visibly generated IDs and warnings; they must not be represented as organizer IDs.
- Duplicate aggregate files are deduplicated by source, paragraph ID and normalized text. Conflicting text under a repeated ID is warned about rather than silently reconciled.
- No image pixels, supplementary attachments, underlying experimental/clinical data, unreported licenses/hashes or publication metadata are inferred.
- Do not use the synthetic data as real research evidence. Platform submission, benchmark scores and whiteboard comparisons are outside this package.
