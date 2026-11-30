#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evidence-bound, two-paper literature knowledge-graph pipeline (stdlib only).

prepare discovers JATS JSON/XML (not PDFs), finalize verifies the model's draft,
and query executes structured queries without a model. No quote is accepted from
another source or paragraph. Exit codes: 0 success, 2 verification/contract
problem, 3 unusable/missing material, 4 invalid invocation.
"""
import argparse
import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import deque

VERSION = "1.0.0"
SCOPED_TYPES = {"physical_sample", "model_instance", "dataset", "condition",
                "numerical_result", "result", "experiment", "specimen"}
ASSERTIONS = {"author_reported", "reported_by_others", "speculative"}


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return default


def read_text(path):
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def write_json(path, value):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.write("\n")


def write_text(path, value):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value)


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return ""


def clean_text(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r" *\n *", "\n", value)
    return value.strip()


def norm_quote(value):
    """Only lossless-ish layout normalization; never repair semantic wording."""
    value = clean_text(value)
    # A line-break hyphen in the source and its absence/presence in a quote are
    # alternate linearizations of the same word. Do not erase ordinary hyphens.
    value = re.sub(r"([A-Za-z])-[ \t]*\n[ \t]*([A-Za-z])", r"\1\2", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip().casefold()


def norm_name(value):
    value = re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", value or "").casefold())
    return re.sub(r"\s+", " ", value).strip()


def evidence_key(ev):
    return (ev.get("source_id", ""), ev.get("paragraph_id", ""), norm_quote(ev.get("quote", "")))


def unique_by(items, key_fn):
    out, seen = [], set()
    for item in items:
        key = key_fn(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def text_value(value):
    """Extract JATS-like mixed JSON text without following nested paragraphs."""
    if value is None:
        return ""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return clean_text(" ".join(filter(None, (text_value(x) for x in value))))
    if isinstance(value, dict):
        parts = []
        for key in ("#text", "text", "_text", "value", "content", "inline_text"):
            if key in value and not isinstance(value[key], (dict, list)):
                parts.append(str(value[key]))
        # Common mixed-content keys. Do not recursively consume nested p tags.
        for key, val in value.items():
            local = key.split(":")[-1].lstrip("@")
            if local in {"italic", "bold", "sub", "sup", "inline-formula", "tex-math",
                         " monospace", "named-content", "xref", "label"}:
                parts.append(text_value(val))
        return clean_text(" ".join(parts))
    return ""


def paragraph_id(obj, tag=""):
    if not isinstance(obj, dict):
        return ""
    for key in ("paragraph_id", "paragraphId", "para_id", "pid"):
        if obj.get(key) not in (None, ""):
            return str(obj[key])
    attrs = obj.get("@attributes") if isinstance(obj.get("@attributes"), dict) else obj
    for key in ("@id", "id", "xml:id", "@xml:id"):
        if attrs.get(key) not in (None, ""):
            return str(attrs[key])
    return ""


def looks_like_paragraph(obj, tag=""):
    if not isinstance(obj, dict):
        return False
    local = tag.split(":")[-1].lower()
    if local in {"p", "paragraph"}:
        return True
    if paragraph_id(obj) and any(k in obj for k in ("text", "#text", "content", "paragraph_text")):
        return True
    return False


def direct_paragraph_text(obj):
    if not isinstance(obj, dict):
        return text_value(obj)
    for key in ("paragraph_text", "text", "#text", "content"):
        if key in obj:
            value = text_value(obj[key])
            if value:
                # Nested JATS inline content may be siblings of #text; append it.
                inline = []
                for k, v in obj.items():
                    if k.split(":")[-1].lstrip("@") in {"italic", "bold", "sub", "sup", "inline-formula", "tex-math"}:
                        inline.append(text_value(v))
                return clean_text(" ".join([value] + inline))
    return text_value(obj)


def extract_json_paragraphs(root):
    """Return paragraphs and section context from arbitrary nested JATS JSON."""
    found = []

    def walk(obj, tag="", section=""):
        if isinstance(obj, list):
            for item in obj:
                walk(item, tag, section)
            return
        if not isinstance(obj, dict):
            return
        local = tag.split(":")[-1]
        next_section = section
        if local == "sec":
            title = obj.get("title")
            if title:
                next_section = text_value(title) or section
        if looks_like_paragraph(obj, tag):
            text = direct_paragraph_text(obj)
            if text:
                item = {"paragraph_id": paragraph_id(obj, tag), "text": text,
                        "section": section, "id_origin": "organizer" if paragraph_id(obj, tag) else "missing"}
                if obj.get("source_id") or obj.get("paper_id"):
                    item["source_id"] = str(obj.get("source_id") or obj.get("paper_id"))
                found.append(item)
            # Nested p elements are unusual; recurse only into explicit containers.
            return
        for key, value in obj.items():
            if key.startswith("@") or key in {"paragraph_id", "paragraphId", "para_id", "pid"}:
                continue
            if key in {"text", "#text", "content", "paragraph_text"} and looks_like_paragraph(obj, tag):
                continue
            walk(value, key, next_section)
    walk(root)
    return found


def extract_xml_paragraphs(path):
    root = ET.parse(path).getroot()
    out = []

    def walk(el, section=""):
        tag = el.tag.split("}")[-1].split(":")[-1]
        sec = section
        if tag == "sec":
            child_title = next((c for c in el if c.tag.split("}")[-1] == "title"), None)
            if child_title is not None:
                sec = clean_text("".join(child_title.itertext())) or section
        if tag == "p":
            text = clean_text("".join(el.itertext()))
            if text:
                out.append({"paragraph_id": el.attrib.get("id", "") or el.attrib.get("{http://www.w3.org/XML/1998/namespace}id", ""),
                            "text": text, "section": section,
                            "id_origin": "organizer" if (el.attrib.get("id") or el.attrib.get("{http://www.w3.org/XML/1998/namespace}id")) else "missing"})
            return
        for child in el:
            walk(child, sec)
    walk(root)
    return out


def metadata_from(obj):
    obj = obj if isinstance(obj, dict) else {}
    meta = {}
    for src, dst in (("source_id", "source_id"), ("paper_id", "source_id"), ("doi", "doi"),
                     ("DOI", "doi"), ("title", "title"), ("authors", "authors"),
                     ("author", "authors"), ("license", "license"), ("licence", "license"),
                     ("source_hash", "source_hash"), ("hash", "source_hash"), ("sha256", "source_hash")):
        if obj.get(src) not in (None, "") and dst not in meta:
            val = obj[src]
            if dst == "title" and isinstance(val, (dict, list)):
                val = text_value(val)
            meta[dst] = val
    if isinstance(meta.get("authors"), list):
        authors = []
        for a in meta["authors"]:
            if isinstance(a, dict):
                name = a.get("name") or " ".join(str(a.get(k, "")) for k in ("given-names", "surname")).strip()
                authors.append(name or text_value(a))
            else:
                authors.append(str(a))
        meta["authors"] = [a for a in authors if a]
    elif meta.get("authors"):
        meta["authors"] = [str(meta["authors"])]
    return meta


def embedded_units(root, default_role):
    """Split an aggregate into independent papers; never clone root metadata."""
    if isinstance(root, list):
        # A top-level list may either be paragraphs or independent paper units.
        if root and all(isinstance(x, dict) and not looks_like_paragraph(x) for x in root):
            units = []
            for i, item in enumerate(root):
                if extract_json_paragraphs(item):
                    role = str(item.get("role") or ("primary" if i == 0 and len(root) == 2 else "secondary" if i == 1 and len(root) == 2 else default_role))
                    units.append((role, metadata_from(item), item))
            if len(units) > 1:
                return units
        return [(default_role, {}, root)]
    if not isinstance(root, dict):
        return [(default_role, {}, root)]
    for key in ("papers", "sources", "documents", "items", "materials"):
        value = root.get(key)
        if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
            units = []
            for i, item in enumerate(value):
                if extract_json_paragraphs(item) or any(k in item for k in ("body", "paragraphs", "article")):
                    role = str(item.get("role") or ("primary" if i == 0 and len(value) == 2 else "secondary" if i == 1 and len(value) == 2 else default_role))
                    units.append((role, metadata_from(item), item))
            if units:
                return units
    units = []
    for key, role in (("primary", "primary"), ("secondary", "secondary"),
                      ("primary_material", "primary"), ("secondary_material", "secondary")):
        if isinstance(root.get(key), dict):
            units.append((role, metadata_from(root[key]), root[key]))
    # Also accept filename-shaped map keys in aggregate material manifests.
    if not units:
        for key, value in root.items():
            low = str(key).lower().replace("-", "_")
            role = "secondary" if "secondary" in low else "primary" if "primary" in low else ""
            if role and isinstance(value, (dict, list)) and extract_json_paragraphs(value):
                units.append((role, metadata_from(value) if isinstance(value, dict) else {}, value))
    if units:
        return units
    # Some aggregate indexes put source_id on every paragraph rather than using
    # paper wrapper objects. Split those identifiers before constructing papers.
    if default_role == "aggregate":
        paras = extract_json_paragraphs(root)
        grouped = {}
        for para in paras:
            if para.get("source_id"):
                grouped.setdefault(str(para["source_id"]), []).append(para)
        if len(grouped) > 1:
            split = []
            for i, (sid, rows) in enumerate(grouped.items()):
                role = "primary" if i == 0 else "secondary" if i == 1 else default_role
                split.append((role, {"source_id": sid}, {"source_id": sid, "paragraphs": rows}))
            return split
    return [(str(root.get("role") or default_role), metadata_from(root), root)]


def manifest_records(manifest):
    records = []
    if isinstance(manifest, dict):
        for key in ("papers", "sources", "documents", "items", "materials"):
            if isinstance(manifest.get(key), list):
                records.extend(x for x in manifest[key] if isinstance(x, dict))
        if not records and any(k in manifest for k in ("doi", "source_id", "title")):
            records = [manifest]
        if not records:
            # Mapping form: {"source-a": {doi: ...}, "source-b": {doi: ...}}
            for key, value in manifest.items():
                if isinstance(value, dict) and any(k in value for k in ("doi", "title", "paragraphs", "material_file")):
                    rec = dict(value)
                    rec.setdefault("source_id", str(key))
                    records.append(rec)
    elif isinstance(manifest, list):
        records = [x for x in manifest if isinstance(x, dict)]
    return records


def record_files(rec):
    vals = []
    for k, v in rec.items():
        if any(t in k.lower() for t in ("file", "path", "material", "xml")) and isinstance(v, str):
            vals.append(os.path.basename(v).lower())
    return vals


def match_manifest(meta, role, filename, records):
    doi = norm_name(str(meta.get("doi", "")))
    sid = str(meta.get("source_id", ""))
    for rec in records:
        rm = metadata_from(rec)
        if sid and str(rec.get("source_id") or rec.get("paper_id") or "") == sid:
            return rec
        if doi and norm_name(str(rm.get("doi", ""))) == doi:
            return rec
        if os.path.basename(filename).lower() in record_files(rec):
            return rec
        if str(rec.get("role", "")) == role:
            return rec
    return {}


def synthesize_id(role, meta, used):
    base = str(meta.get("source_id") or "").strip()
    if not base:
        base = "source-" + role
    candidate, n = base, 2
    while candidate in used:
        candidate = "%s-%d" % (base, n)
        n += 1
    used.add(candidate)
    return candidate


def prepare_corpus(input_dir, case):
    warnings = []
    files = []
    for root, dirs, names in os.walk(input_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for name in sorted(names):
            if name.lower().endswith((".json", ".xml")):
                files.append(os.path.join(root, name))
    by_name = {}
    for p in files:
        by_name.setdefault(os.path.basename(p).lower(), []).append(p)
    manifest_path = (by_name.get("corpus-manifest.json") or [None])[0]
    manifest = read_json(manifest_path, {}) if manifest_path else {}
    records = manifest_records(manifest)
    if not manifest_path:
        warnings.append("corpus-manifest.json missing; hashes/licenses are unavailable unless embedded")

    candidates = []
    # Aggregate is intentionally last: standalone originals take precedence.
    for basename in ("primary-material.json", "secondary-material.json", "material.json"):
        for p in by_name.get(basename, []):
            candidates.append((p, "primary" if "primary" in basename and "secondary" not in basename else "secondary" if "secondary" in basename else "aggregate"))
    for p in files:
        if p in candidates or p == manifest_path or os.path.basename(p).lower() == "case.json":
            continue
        base = os.path.basename(p).lower()
        if base.endswith(".xml"):
            role = "secondary" if "secondary" in base else "primary" if "primary" in base else "unknown"
            candidates.append((p, role))
        elif base.startswith(("primary", "secondary")) and base.endswith(".json") and p not in [x[0] for x in candidates]:
            candidates.append((p, "secondary" if base.startswith("secondary") else "primary"))

    papers = {}
    duplicate_count = 0
    for path, default_role in sorted(candidates, key=lambda x: (0 if "material.json" != os.path.basename(x[0]).lower() else 1, x[0])):
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext == ".xml":
                units = [(default_role, metadata_from(read_json(os.path.splitext(path)[0] + ".json", {})), extract_xml_paragraphs(path))]
            else:
                root = read_json(path)
                if root is None:
                    warnings.append("Unreadable JSON skipped: " + path)
                    continue
                units = [(r, m, extract_json_paragraphs(obj)) for r, m, obj in embedded_units(root, default_role)]
        except (ET.ParseError, OSError, ValueError) as exc:
            warnings.append("Unparseable material skipped: %s (%s)" % (path, exc))
            continue
        for role, meta, paras in units:
            if not paras:
                continue
            rec = match_manifest(meta, role, path, records)
            rm = metadata_from(rec)
            # Rec metadata augments, never overwrites explicit paper metadata.
            combined = dict(rm)
            combined.update({k: v for k, v in meta.items() if v not in (None, "", [])})
            sid = synthesize_id(role, combined, set(papers))
            # Re-aggregate into an existing explicitly identified source.
            explicit = str(combined.get("source_id") or "")
            if explicit and explicit in papers:
                sid = explicit
                papers[sid]["paragraphs"].extend(paras)
                papers[sid]["files"].append(os.path.relpath(path, input_dir))
                continue
            existing_for_file_role = next((p for p in papers.values() if p["role"] == role and
                                           ((combined.get("doi") and p.get("doi") == combined.get("doi")) or
                                            (os.path.basename(path).lower() in p.get("source_file_names", [])))), None)
            if existing_for_file_role:
                sid = existing_for_file_role["source_id"]
                existing_for_file_role["paragraphs"].extend(paras)
                existing_for_file_role["files"].append(os.path.relpath(path, input_dir))
                continue
            root_meta = metadata_from(case)
            if role == "primary":
                for k in ("doi", "title", "authors"):
                    if not combined.get(k) and root_meta.get(k):
                        combined[k] = root_meta[k]
            entry = {"source_id": sid, "role": role,
                     "title": combined.get("title", ""), "doi": combined.get("doi", ""),
                     "authors": combined.get("authors", []),
                     "license": rm.get("license", combined.get("license")),
                     "source_hash": rm.get("source_hash", combined.get("source_hash")),
                     "input_sha256": sha256_file(path),
                     "files": [os.path.relpath(path, input_dir)],
                     "source_file_names": [os.path.basename(path).lower()],
                     "paragraphs": paras}
            papers[sid] = entry

    # Deduplicate aggregate/original copies only by identical source+paragraph ID.
    output = []
    for p in papers.values():
        unique = {}
        generated = 0
        for para in p.pop("paragraphs"):
            pid = para.get("paragraph_id") or ""
            if not pid:
                generated += 1
                pid = "generated-%s-%04d" % (p["source_id"], generated)
                para["id_origin"] = "generated-not-organizer"
            key = (pid, norm_quote(para["text"]))
            if key in unique:
                duplicate_count += 1
                continue
            # Same ID with conflicting text is retained as separate candidates only
            # when exact source/format differs; evidence lookup rejects ambiguity.
            if any(k[0] == pid for k in unique) and (pid, norm_quote(para["text"])) not in unique:
                warnings.append("Conflicting text for %s/%s; exact lookup is ambiguous" % (p["source_id"], pid))
            para = dict(para)
            para["paragraph_id"] = pid
            unique[key] = para
        p.pop("source_file_names", None)
        p["paragraphs"] = list(unique.values())
        p["paragraph_count"] = len(p["paragraphs"])
        if generated:
            warnings.append("%d paragraph(s) in %s lacked organizer IDs; generated-* anchors are explicitly marked" %
                            (generated, p["source_id"]))
        if not p.get("doi") or not p.get("title"):
            warnings.append("Incomplete independent metadata for %s; root metadata was not copied" % p["source_id"])
        output.append(p)
    duplicate_identity = False
    for i, left in enumerate(output):
        for right in output[i + 1:]:
            same_doi = bool(left.get("doi") and right.get("doi") and
                            norm_name(str(left["doi"])) == norm_name(str(right["doi"])))
            same_title = bool(left.get("title") and right.get("title") and
                              norm_name(str(left["title"])) == norm_name(str(right["title"])))
            if same_doi or same_title:
                duplicate_identity = True
                warnings.append("Sources %s and %s share DOI/title; they may be formats of one paper, not independent evidence" %
                                (left["source_id"], right["source_id"]))
    independent = len(output) >= 2 and not duplicate_identity
    if not independent:
        warnings.append("Fewer than two independently identified papers were recovered")
    if duplicate_count:
        warnings.append("Deduplicated %d repeated aggregate/format copies" % duplicate_count)
    status = "ok" if independent else "partial" if output else "blocked"
    return output, warnings, status, manifest


def contract_fields(case):
    oc = case.get("output_contract", case.get("outputContract", {})) if isinstance(case, dict) else {}
    if isinstance(oc, list):
        return [str(x) for x in oc]
    if not isinstance(oc, dict):
        return []
    for key in ("required", "fields"):
        if isinstance(oc.get(key), list):
            vals = []
            for x in oc[key]:
                vals.append(str(x.get("name")) if isinstance(x, dict) and x.get("name") else str(x))
            return vals
    if isinstance(oc.get("properties"), dict):
        return list(oc["properties"])
    return [k for k in oc if k not in {"description", "notes", "version"}]


def cmd_prepare(args):
    case = read_json(args.case, {}) or {}
    input_dir = os.path.dirname(os.path.abspath(args.case)) if args.case else args.input
    if args.input:
        input_dir = args.input
    os.makedirs(args.work, exist_ok=True)
    # Honest skeleton exists before any discovery/parsing failure.
    skeleton = {"case_id": case.get("case_id") or case.get("id") or "unknown",
                "status": "blocked", "contract_fields": contract_fields(case), "sources": [],
                "warnings": ["Preparation has not completed"]}
    write_json(os.path.join(args.work, "prepare.json"), skeleton)
    write_json(os.path.join(args.work, "papers.json"), {"papers": []})
    write_text(os.path.join(args.work, "evidence.jsonl"), "")
    write_text(os.path.join(args.work, "reading_digest.md"),
               "# Literature digest\n\n> BLOCKED: no material has been prepared yet. No PDF pages are supplied or inferred.\n")
    try:
        papers, warnings, status, manifest = prepare_corpus(input_dir, case)
    except Exception as exc:
        skeleton["warnings"] = ["Preparation failed: %s: %s" % (type(exc).__name__, exc)]
        write_json(os.path.join(args.work, "prepare.json"), skeleton)
        print(json.dumps(skeleton, ensure_ascii=False))
        return 3
    public_papers = [{k: v for k, v in p.items() if k != "paragraphs"} for p in papers]
    write_json(os.path.join(args.work, "papers.json"), {"papers": public_papers})
    lines = []
    digest = ["# Literature evidence digest", "",
              "> Positions are organizer JATS paragraph IDs, **not PDF pages**. Inline formulas may be linearized; consult optional publisher XML. Only short, exact quotes from the matching source and paragraph are valid evidence.", ""]
    for p in papers:
        digest.extend(["## %s — %s" % (p["source_id"], p.get("title") or "title not recovered"), "",
                       "DOI: %s | role: %s | license: %s | source hash: %s" %
                       (p.get("doi") or "not reported", p["role"], p.get("license") or "not supplied", p.get("source_hash") or "not supplied"), ""])
        for para in p["paragraphs"]:
            ev = {"source_id": p["source_id"], "paragraph_id": para["paragraph_id"],
                  "section": para.get("section", ""), "text": para["text"],
                  "id_origin": para.get("id_origin", "organizer"),
                  "source_files": p["files"], "input_sha256": p.get("input_sha256"),
                  "source_hash": p.get("source_hash"), "license": p.get("license")}
            lines.append(json.dumps(ev, ensure_ascii=False, sort_keys=True))
            text = para["text"] if len(para["text"]) <= args.digest_chars_per_paragraph else para["text"][:args.digest_chars_per_paragraph] + " … [truncated digest; evidence.jsonl retains full paragraph]"
            digest.append("[%s / %s / %s] %s" % (p["source_id"], para["paragraph_id"], para.get("section") or "section not labeled", text))
            digest.append("")
    write_text(os.path.join(args.work, "evidence.jsonl"), "\n".join(lines) + ("\n" if lines else ""))
    write_text(os.path.join(args.work, "reading_digest.md"), "\n".join(digest))
    prep = {"case_id": skeleton["case_id"], "status": status,
            "contract_fields": contract_fields(case), "sources": public_papers,
            "warnings": warnings, "input_dir": os.path.abspath(input_dir),
            "pipeline_version": VERSION, "pdf_pages": None,
            "position_semantics": "organizer JATS paragraph_id; no PDF pagination"}
    write_json(os.path.join(args.work, "prepare.json"), prep)
    print(json.dumps({"status": status, "papers": len(papers),
                      "paragraphs": sum(p["paragraph_count"] for p in papers),
                      "warnings": warnings, "work": os.path.abspath(args.work)}, ensure_ascii=False, indent=2))
    return 0 if status == "ok" else 3


def load_evidence(work):
    lookup = {}
    order = []
    path = os.path.join(work, "evidence.jsonl")
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                key = (row.get("source_id"), row.get("paragraph_id"))
                order.append(row)
                lookup.setdefault(key, []).append(row)
    except (OSError, ValueError):
        pass
    return lookup, order


def verify_evidence(ev, lookup, owner):
    if isinstance(ev, str):
        ev = {"quote": ev}
    if not isinstance(ev, dict):
        ev = {}
    out = dict(ev)
    out.update({"source_id": str(ev.get("source_id") or ""),
                "paragraph_id": str(ev.get("paragraph_id") or ev.get("pid") or ""),
                "quote": ev.get("quote") or "", "owner": owner,
                "verified": False})
    q = norm_quote(out["quote"])
    if not q:
        out["reason"] = "empty quote"
        return out
    rows = lookup.get((out["source_id"], out["paragraph_id"]), [])
    if not rows:
        out["reason"] = "source_id/paragraph_id not found; no cross-source fallback is allowed"
        return out
    matches = [r for r in rows if q in norm_quote(r.get("text", ""))]
    if not matches:
        out["reason"] = "quote not found after NFKC/whitespace/line-break-hyphen normalization in the declared source and paragraph"
        return out
    # If duplicate formats disagree, only an exact matching paragraph is support.
    out["verified"] = True
    out["check_type"] = "machine-verified-nfkc-whitespace-hyphenation"
    out["section"] = matches[0].get("section", "")
    out["source_hash"] = matches[0].get("source_hash")
    out["license"] = matches[0].get("license")
    return out


def verify_list(items, lookup, owner):
    return [verify_evidence(ev, lookup, owner) for ev in as_list(items)]


def all_forms(node):
    forms = [node.get("label") or node.get("name") or ""]
    forms += [str(x) for x in as_list(node.get("aliases")) if not isinstance(x, dict)]
    for sf in as_list(node.get("surface_forms")):
        if isinstance(sf, dict):
            forms.append(str(sf.get("form") or sf.get("text") or ""))
        else:
            forms.append(str(sf))
    return list(dict.fromkeys(x.strip() for x in forms if x and x.strip()))


def canonical_node(node):
    if node.get("canonical_form"):
        return str(node["canonical_form"])
    if node.get("label") or node.get("name"):
        return str(node.get("label") or node.get("name"))
    forms = all_forms(node)
    return forms[0] if forms else "unnamed"


def scope_of(node):
    scope = str(node.get("scope") or "").strip()
    if scope:
        return scope
    et = str(node.get("entity_type") or node.get("type") or "concept")
    return et if et in SCOPED_TYPES else "concept"


def node_fingerprint(node):
    return {norm_name(x) for x in all_forms(node) if norm_name(x)}


def source_set(node):
    srcs = {str(ev.get("source_id")) for ev in as_list(node.get("evidence")) if isinstance(ev, dict) and ev.get("source_id")}
    for sf in as_list(node.get("surface_forms")):
        if isinstance(sf, dict) and sf.get("source_id"):
            srcs.add(str(sf["source_id"]))
    if node.get("source_id"):
        srcs.add(str(node["source_id"]))
    return srcs


def build_merge_decisions(draft, raw_nodes):
    decisions = [dict(x) for x in as_list(draft.get("merge_decisions")) if isinstance(x, dict)]
    nonmerge = [dict(x) for x in as_list(draft.get("non_merge", draft.get("non_merges", []))) if isinstance(x, dict)]
    explicit_non = set()
    for d in nonmerge:
        members = d.get("candidates") or d.get("nodes") or [d.get("left"), d.get("right")]
        members = tuple(sorted(str(x) for x in as_list(members) if x))
        if len(members) >= 2:
            explicit_non.add((members[0], members[1]))
    by_ref = {str(n.get("draft_id") or n.get("id")): n for n in raw_nodes}
    parent = {str(n.get("draft_id") or n.get("id")): str(n.get("draft_id") or n.get("id")) for n in raw_nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    validated = []
    for i, dec in enumerate(decisions, 1):
        d = dict(dec)
        d.setdefault("decision_id", "M%04d" % i)
        candidates = d.get("candidates") or d.get("nodes") or [d.get("left"), d.get("right")]
        candidates = [str(x) for x in as_list(candidates) if x and str(x) in parent]
        d["candidates"] = candidates
        requested = str(d.get("decision") or d.get("action") or "").lower() in {"merge", "accepted", "accept", "merged", "true"}
        d.setdefault("basis", d.get("rationale") or "not supplied")
        d.setdefault("confidence", "not supplied")
        if not requested:
            d["applied"] = False
            d.setdefault("decision", "non_merge")
            validated.append(d)
            continue
        if len(candidates) < 2:
            d.update({"applied": False, "decision": "rejected", "rejection_reason": "fewer than two valid draft node references"})
            validated.append(d)
            continue
        nodes = [by_ref[x] for x in candidates]
        incompatible = any(scope_of(n) in SCOPED_TYPES and (len(source_set(n)) != 1 or source_set(n) != source_set(nodes[0])) for n in nodes)
        same_name_only = all(node_fingerprint(nodes[0]) & node_fingerprint(n) for n in nodes[1:])
        basis_text = str(d.get("basis") or "").strip()
        if incompatible:
            d.update({"applied": False, "decision": "rejected", "rejection_reason": "physical/model/dataset/condition/result instances cannot merge across sources"})
        elif not basis_text or basis_text == "not supplied" or (same_name_only and norm_name(basis_text) in {"same name", "同名", "名称相同"}):
            d.update({"applied": False, "decision": "rejected", "rejection_reason": "same name alone is not evidence of identity; provide independent alias/definitional evidence"})
        elif any(tuple(sorted((candidates[0], x))) in explicit_non for x in candidates[1:]):
            d.update({"applied": False, "decision": "rejected", "rejection_reason": "explicit non_merge/conflict record"})
        else:
            root = candidates[0]
            for x in candidates[1:]:
                a, b = find(root), find(x)
                if a != b:
                    parent[b] = a
            d.update({"applied": True, "decision": "merge"})
        validated.append(d)
    groups = {}
    for ref in parent:
        groups.setdefault(find(ref), []).append(ref)
    return validated, nonmerge, groups


def stable_node_key(node, group_refs):
    explicit = node.get("stable_key")
    if explicit:
        return str(explicit)
    scope = scope_of(node)
    name = norm_name(canonical_node(node)) or "unnamed"
    typ = str(node.get("entity_type") or node.get("type") or "concept")
    base = "%s:%s:%s" % (scope, typ, name)
    if scope in SCOPED_TYPES:
        src = sorted(source_set(node))
        base += ":" + (src[0] if src else "unknown-source")
    return base


def merge_raw_group(nodes):
    out = dict(nodes[0])
    out["label"] = canonical_node(nodes[0])
    out["entity_type"] = out.get("entity_type") or out.get("type") or "concept"
    out["scope"] = scope_of(out)
    forms, aliases, evidence = [], [], []
    for n in nodes:
        for sf in as_list(n.get("surface_forms")):
            forms.append(sf)
        for form in all_forms(n):
            if form != out["label"]:
                aliases.append(form)
        evidence.extend(as_list(n.get("evidence")))
    out["surface_forms"] = forms or [{"form": f, "source_id": next(iter(source_set(nodes[0])), "")} for f in all_forms(nodes[0])]
    out["aliases"] = list(dict.fromkeys(aliases))
    out["evidence"] = evidence
    return out


def prepare_nodes(draft, previous_nodes):
    raw = []
    for i, n in enumerate(as_list(draft.get("nodes")), 1):
        if not isinstance(n, dict):
            continue
        item = dict(n)
        item["draft_id"] = str(n.get("draft_id") or n.get("id") or "d%04d" % i)
        raw.append(item)
    decisions, nonmerge, groups = build_merge_decisions(draft, raw)
    by_ref = {n["draft_id"]: n for n in raw}
    merged, ref_to_group = [], {}
    for gi, (root, refs) in enumerate(sorted(groups.items()), 1):
        ns = [by_ref[r] for r in refs]
        group = merge_raw_group(ns)
        group["group_id"] = "g%04d" % gi
        group["group_refs"] = sorted(refs)
        group["stable_key_explicit"] = any(bool(n.get("stable_key")) for n in ns)
        group["stable_key"] = stable_node_key(group, refs)
        merged.append(group)
        for r in refs:
            ref_to_group[r] = group["group_id"]
    return merged, ref_to_group, decisions, nonmerge


def assign_node_ids(nodes, previous):
    prev_by_key = {}
    for p in previous:
        if p.get("stable_key"):
            prev_by_key.setdefault(p["stable_key"], []).append(p)
    used = set()
    max_id = 0
    for p in previous:
        m = re.fullmatch(r"N(\d+)", str(p.get("id", "")))
        if m:
            max_id = max(max_id, int(m.group(1)))
        used.add(p.get("id"))
    # Previous nodes are retained for delta updates, then current nodes reuse IDs.
    result = []
    current_by_group = {}
    previous_unmatched = list(previous)
    matched_previous_ids = set()
    for n in nodes:
        candidates = [p for p in prev_by_key.get(n["stable_key"], []) if p.get("id") not in matched_previous_ids]
        match = candidates[0] if len(candidates) == 1 else None
        # A name-identical concept from a new source is NOT automatically the
        # prior node. Reuse on a key alone only for an explicit stable_key, an
        # already shared source, or source-less deterministic local nodes.
        if match is not None and not n.get("stable_key_explicit"):
            old_sources, new_sources = source_set(match), source_set(n)
            if old_sources and new_sources and not (old_sources & new_sources):
                match = None
        if match is None:
            for p in candidates:
                old_sources, new_sources = source_set(p), source_set(n)
                shared = not old_sources or not new_sources or bool(old_sources & new_sources)
                if shared and node_fingerprint(p) & node_fingerprint(n) and scope_of(p) == scope_of(n):
                    match = p
                    break
        key = n["stable_key"]
        existing_keys = {x.get("stable_key") for x in result}
        if key in existing_keys or (match is None and key in prev_by_key):
            src = sorted(source_set(n))
            key += ":unmerged:" + (src[0] if src else hashlib.sha1(json.dumps(all_forms(n), ensure_ascii=False).encode()).hexdigest()[:10])
            n["stable_key"] = key
            # A prior disambiguated, deliberately unmerged node must also keep
            # its ID on the next delta run (not just full two-paper reruns).
            suffix_matches = [p for p in prev_by_key.get(key, []) if p.get("id") not in matched_previous_ids]
            if match is None and len(suffix_matches) == 1:
                possible = suffix_matches[0]
                old_sources, new_sources = source_set(possible), source_set(n)
                if (not old_sources or not new_sources or old_sources & new_sources) and node_fingerprint(possible) & node_fingerprint(n):
                    match = possible
        if match is None:
            # Three or more same-named, deliberately separate objects need a
            # deterministic disambiguator beyond source_id.
            signature = hashlib.sha1(json.dumps(sorted(n.get("group_refs", [])), ensure_ascii=False).encode("utf-8")).hexdigest()[:10]
            base_key, serial = key, 0
            while key in {x.get("stable_key") for x in result} or (
                    key in prev_by_key and all(p.get("id") in matched_previous_ids for p in prev_by_key[key])):
                serial += 1
                key = base_key + ":same-" + signature + ("-%d" % serial if serial > 1 else "")
                n["stable_key"] = key
                exact = [p for p in prev_by_key.get(key, []) if p.get("id") not in matched_previous_ids]
                if len(exact) == 1 and node_fingerprint(exact[0]) & node_fingerprint(n):
                    match = exact[0]
                    break
        if match is not None:
            nid = match["id"]
            matched_previous_ids.add(nid)
            if match in previous_unmatched:
                previous_unmatched.remove(match)
            # Keep original canonical identity and surface history.
            n["label"] = match.get("label") or n["label"]
            n["aliases"] = list(dict.fromkeys(as_list(match.get("aliases")) + as_list(n.get("aliases"))))
            n["evidence"] = unique_by(as_list(match.get("evidence")) + as_list(n.get("evidence")),
                                      lambda e: evidence_key(e if isinstance(e, dict) else {"quote": str(e)}))
            n["surface_forms"] = unique_by(as_list(match.get("surface_forms")) + as_list(n.get("surface_forms")),
                                           lambda s: json.dumps(s, ensure_ascii=False, sort_keys=True, default=str))
            n["added"] = False
            n["merged_previous"] = True
        else:
            max_id += 1
            nid = "N%04d" % max_id
            n["added"] = True
            n["merged_previous"] = False
        n["id"] = nid
        used.add(nid)
        result.append(n)
        current_by_group[n["group_id"]] = nid
    for old in previous_unmatched:
        item = dict(old)
        item["added"] = False
        item["retained_from_previous"] = True
        result.append(item)
    return result, current_by_group, previous_unmatched


def condition_text(edge):
    conditions = edge.get("conditions", edge.get("condition", []))
    if isinstance(conditions, str):
        return conditions
    vals = []
    for c in as_list(conditions):
        vals.append(str(c.get("text") or c.get("condition") or "") if isinstance(c, dict) else str(c))
    return " | ".join(x for x in vals if x)


def prepare_edges(draft, ref_to_node, nodes):
    by_id = {n["id"]: n for n in nodes}
    edges = []
    for i, e in enumerate(as_list(draft.get("edges")), 1):
        if not isinstance(e, dict):
            continue
        item = dict(e)
        item["draft_id"] = str(e.get("draft_id") or e.get("id") or "ed%04d" % i)
        sref = str(e.get("subject", e.get("from", e.get("source", ""))))
        oref = str(e.get("object", e.get("to", e.get("target", ""))))
        item["subject"] = ref_to_node.get(sref, sref)
        item["object"] = ref_to_node.get(oref, oref)
        item["relation"] = str(item.get("relation") or item.get("predicate") or "related_to")
        item["direction"] = "subject_to_object"
        supplied_direction = str(e.get("direction") or "subject_to_object")
        item["direction_verified"] = supplied_direction in {"subject_to_object", "directed", "->", ""}
        item["assertion"] = str(e.get("assertion") or "author_reported")
        item["stable_key"] = str(e.get("stable_key") or "%s|%s|%s|%s|%s" %
                                 (item["subject"], item["relation"], item["object"], item["assertion"], norm_name(condition_text(item))))
        edges.append(item)
    return edges


def assign_edge_ids(edges, previous):
    prev = {e.get("stable_key"): e for e in previous if e.get("stable_key")}
    max_id = max([int(m.group(1)) for e in previous for m in [re.fullmatch(r"E(\d+)", str(e.get("id", "")))] if m] or [0])
    result = []
    for e in edges:
        old = prev.get(e["stable_key"])
        if old:
            e["id"] = old["id"]
            e["evidence"] = unique_by(as_list(old.get("evidence")) + as_list(e.get("evidence")),
                                      lambda x: evidence_key(x if isinstance(x, dict) else {"quote": str(x)}))
            e["added"] = False
        else:
            max_id += 1
            e["id"] = "E%04d" % max_id
            e["added"] = True
        result.append(e)
    new_keys = {e.get("stable_key") for e in edges}
    for old in previous:
        if old.get("stable_key") not in new_keys:
            item = dict(old)
            item["added"] = False
            item["retained_from_previous"] = True
            result.append(item)
    return result


def node_public(n, lookup):
    out = {k: v for k, v in n.items() if not k.startswith("_") and k not in {"group_id", "group_refs", "draft_id", "stable_key_explicit"}}
    out["evidence"] = verify_list(n.get("evidence"), lookup, "node:" + str(n.get("id")))
    # Preserve surface provenance and ensure all surface forms remain visible.
    forms = []
    for sf in as_list(n.get("surface_forms")):
        if isinstance(sf, dict):
            forms.append(dict(sf))
        else:
            forms.append({"form": str(sf)})
    known = {str(x.get("form")) for x in forms}
    for form in all_forms(n):
        if form not in known:
            forms.append({"form": form})
    out["surface_forms"] = forms
    out["substantive"] = bool(out.get("substantive", True))
    out["verification"] = {"evidence_total": len(out["evidence"]),
                           "evidence_verified": sum(1 for e in out["evidence"] if e["verified"])}
    return out


def edge_public(e, lookup):
    out = dict(e)
    out["evidence"] = verify_list(e.get("evidence"), lookup, "edge:" + str(e.get("id")))
    out["substantive"] = bool(out.get("substantive", True))
    out["verification"] = {"evidence_total": len(out["evidence"]),
                           "evidence_verified": sum(1 for x in out["evidence"] if x["verified"])}
    out["direction"] = "subject_to_object"
    return out


def collect_subgraph(graph, node_ids, edge_ids):
    node_map = {n["id"]: n for n in graph.get("nodes", [])}
    edge_map = {e["id"]: e for e in graph.get("edges", [])}
    edges = [edge_map[x] for x in dict.fromkeys(edge_ids) if x in edge_map]
    for e in edges:
        node_ids.extend([e.get("subject"), e.get("object")])
    nodes = [node_map[x] for x in dict.fromkeys(node_ids) if x in node_map]
    return {"nodes": nodes, "edges": edges,
            "evidence": {"nodes": {n["id"]: n.get("evidence", []) for n in nodes},
                         "edges": {e["id"]: e.get("evidence", []) for e in edges}}}


def resolve_node(graph, ref):
    if not ref:
        return []
    ref = str(ref)
    exact = [n for n in graph.get("nodes", []) if n.get("id") == ref]
    if exact:
        return exact
    needle = norm_name(ref)
    return [n for n in graph.get("nodes", []) if needle and any(needle == norm_name(f) or needle in norm_name(f) for f in all_forms(n))]


def execute_query(graph, spec, index=1):
    q = dict(spec) if isinstance(spec, dict) else {}
    qid = str(q.get("query_id") or q.get("id") or "Q%02d" % index)
    typ = str(q.get("type") or q.get("query_type") or "node").lower()
    params = q.get("parameters") if isinstance(q.get("parameters"), dict) else q
    nodes, edges, extra = [], [], {}
    if typ in {"node", "entity"}:
        nodes = resolve_node(graph, params.get("node_id") or params.get("label") or params.get("name") or params.get("query"))
        ids = {n["id"] for n in nodes}
        edges = [e for e in graph.get("edges", []) if e.get("subject") in ids or e.get("object") in ids]
    elif typ in {"relation", "edge"}:
        rel = norm_name(str(params.get("relation") or params.get("predicate") or ""))
        subject = params.get("subject")
        object_ = params.get("object")
        edges = [e for e in graph.get("edges", []) if (not rel or rel == norm_name(str(e.get("relation")))) and
                 (not subject or e.get("subject") in {n["id"] for n in resolve_node(graph, subject)}) and
                 (not object_ or e.get("object") in {n["id"] for n in resolve_node(graph, object_)})]
        nodes = [x for e in edges for x in (e.get("subject"), e.get("object"))]
    elif typ in {"neighbors", "neighbours", "neighbor"}:
        starts = resolve_node(graph, params.get("node_id") or params.get("label") or params.get("name"))
        hops = max(1, min(int(params.get("hops", 1)), 6))
        direction = str(params.get("direction") or "any")
        seen = {n["id"] for n in starts}
        frontier = set(seen)
        for _ in range(hops):
            selected = []
            next_frontier = set()
            for e in graph.get("edges", []):
                if direction in {"any", "out", "outgoing"} and e.get("subject") in frontier:
                    selected.append(e)
                    if e.get("object") not in seen:
                        next_frontier.add(e.get("object"))
                    seen.add(e.get("object"))
                if direction in {"any", "in", "incoming"} and e.get("object") in frontier:
                    selected.append(e)
                    if e.get("subject") not in seen:
                        next_frontier.add(e.get("subject"))
                    seen.add(e.get("subject"))
            edges.extend(selected)
            frontier = next_frontier
            if not frontier:
                break
        nodes = sorted(seen)
        extra["start_nodes"] = [n["id"] for n in starts]
        extra["hops"] = hops
    elif typ == "path":
        starts = resolve_node(graph, params.get("from") or params.get("source"))
        targets = {n["id"] for n in resolve_node(graph, params.get("to") or params.get("target"))}
        max_hops = max(0, min(int(params.get("max_hops", 3)), 8))
        directed = params.get("directed", True) is not False
        paths = []
        for start in starts:
            queue = deque([(start["id"], [start["id"]], [])])
            while queue:
                cur, ns, es = queue.popleft()
                if cur in targets:
                    paths.append({"nodes": ns, "edges": es}); continue
                if len(es) >= max_hops:
                    continue
                for e in graph.get("edges", []):
                    nxt = None
                    if e.get("subject") == cur:
                        nxt = e.get("object")
                    elif not directed and e.get("object") == cur:
                        nxt = e.get("subject")
                    if nxt and nxt not in ns:
                        queue.append((nxt, ns + [nxt], es + [e["id"]]))
        nodes = [x for p in paths for x in p["nodes"]]
        edges = [x for p in paths for x in p["edges"]]
        edges = [next(e for e in graph.get("edges", []) if e["id"] == x) for x in edges]
        extra["paths"] = paths
        extra["no_path"] = not paths
    elif typ == "evidence":
        target = str(params.get("target_id") or params.get("id") or "")
        nodes = [n for n in graph.get("nodes", []) if n["id"] == target]
        edges = [e for e in graph.get("edges", []) if e["id"] == target]
        extra["target_type"] = params.get("target_type") or ("node" if nodes else "edge" if edges else "unknown")
    else:
        extra["error"] = "unsupported query type: " + typ
    edge_ids = [e["id"] if isinstance(e, dict) else str(e) for e in edges]
    node_ids = [n["id"] if isinstance(n, dict) else str(n) for n in nodes]
    subgraph = collect_subgraph(graph, node_ids, edge_ids)
    return {"query_id": qid, "description": q.get("description") or q.get("question") or "",
            "type": typ, "parameters": {k: v for k, v in params.items() if k in
            {"node_id", "label", "name", "query", "relation", "predicate", "subject", "object", "hops", "direction", "from", "source", "to", "target", "max_hops", "directed", "target_id", "id", "target_type"}},
            "executed": True, "status": "no_results" if not subgraph["nodes"] and not subgraph["edges"] else "ok",
            "result_count": {"nodes": len(subgraph["nodes"]), "edges": len(subgraph["edges"])},
            "subgraph": subgraph, **extra}


def run_queries(graph, specs):
    specs = list(specs or [])
    nodes, edges = graph.get("nodes", []), graph.get("edges", [])
    if len(specs) < 3:
        first = nodes[0]["id"] if nodes else "NO_SUCH_NODE"
        specs.append({"query_id": "Q_auto_node", "description": "Find a graph node and incident evidence", "type": "node", "parameters": {"node_id": first}})
    if len(specs) < 3:
        rel = edges[0].get("relation") if edges else "NO_SUCH_RELATION"
        specs.append({"query_id": "Q_auto_relation", "description": "Find relations of a stated type", "type": "relation", "parameters": {"relation": rel}})
    while len(specs) < 3:
        first = nodes[0]["id"] if nodes else "NO_SUCH_NODE"
        specs.append({"query_id": "Q_auto_%02d" % (len(specs) + 1), "description": "Inspect one-hop neighbors; empty is a valid result", "type": "neighbors", "parameters": {"node_id": first, "hops": 1}})
    return [execute_query(graph, s, i + 1) for i, s in enumerate(specs)]


def graphml(graph, path):
    root = ET.Element("graphml", {"xmlns": "http://graphml.graphdrawing.org/xmlns"})
    for kid, domain, name in (("n_label", "node", "label"), ("n_type", "node", "entity_type"),
                              ("n_sources", "node", "sources"), ("n_evidence", "node", "evidence_json"),
                              ("e_relation", "edge", "relation"), ("e_assertion", "edge", "assertion"),
                              ("e_conditions", "edge", "conditions"), ("e_evidence", "edge", "evidence_json")):
        ET.SubElement(root, "key", {"id": kid, "for": domain, "attr.name": name, "attr.type": "string"})
    g = ET.SubElement(root, "graph", {"id": "literature_graph", "edgedefault": "directed"})
    for n in graph.get("nodes", []):
        el = ET.SubElement(g, "node", {"id": str(n["id"])})
        for kid, val in (("n_label", n.get("label", "")), ("n_type", n.get("entity_type", "")),
                         ("n_sources", json.dumps(sorted(source_set(n)), ensure_ascii=False)),
                         ("n_evidence", json.dumps(n.get("evidence", []), ensure_ascii=False))):
            ET.SubElement(el, "data", {"key": kid}).text = str(val)
    for e in graph.get("edges", []):
        el = ET.SubElement(g, "edge", {"id": str(e["id"]), "source": str(e.get("subject")), "target": str(e.get("object"))})
        for kid, val in (("e_relation", e.get("relation", "")), ("e_assertion", e.get("assertion", "")),
                         ("e_conditions", condition_text(e)), ("e_evidence", json.dumps(e.get("evidence", []), ensure_ascii=False))):
            ET.SubElement(el, "data", {"key": kid}).text = str(val)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def render_csvs(graph, output):
    with open(os.path.join(output, "nodes.csv"), "w", encoding="utf-8", newline="") as f:
        fields = ["id", "stable_key", "label", "entity_type", "scope", "aliases", "surface_forms", "attributes", "evidence", "added", "merged_previous"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for n in graph.get("nodes", []):
            row = dict(n)
            for k in ("aliases", "surface_forms", "attributes", "evidence"):
                row[k] = json.dumps(n.get(k, [] if k != "attributes" else {}), ensure_ascii=False)
            w.writerow(row)
    with open(os.path.join(output, "edges.csv"), "w", encoding="utf-8", newline="") as f:
        fields = ["id", "stable_key", "subject", "relation", "object", "direction", "assertion", "conditions", "evidence", "added"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for e in graph.get("edges", []):
            row = dict(e)
            row["conditions"] = condition_text(e)
            row["evidence"] = json.dumps(e.get("evidence", []), ensure_ascii=False)
            w.writerow(row)


def render_notes(result, queries):
    lines = ["# Evidence-bound literature knowledge graph", "",
             "**Synthetic/example outputs must be labeled separately; this file describes only the current input corpus.**", "",
             "Case: `%s`  " % result.get("case_id"), "Status: `%s`  " % result.get("status"),
             "Positions: organizer JATS `paragraph_id`; no PDF page numbers are available or inferred.", "",
             "## Independent sources", ""]
    for s in result.get("sources", []):
        lines.append("- **%s** — %s; DOI: %s; license: %s; source hash: %s" %
                     (s.get("source_id"), s.get("title") or "title not recovered", s.get("doi") or "not recovered",
                      s.get("license") or "not supplied", s.get("source_hash") or "not supplied"))
    lines += ["", "## Alignment and safeguards", "",
              "Only explicit, justified merge decisions are applied. Same-name physical samples, model instances, datasets, conditions and numerical results remain distinct unless identity is established within one source.", "",
              "### Merge decisions", ""]
    for m in result["main_result"].get("merge_decisions", []):
        lines.append("- `%s` %s: %s; basis: %s; confidence: %s; applied: %s%s" %
                     (m.get("decision_id"), m.get("decision"), ", ".join(m.get("candidates", [])), m.get("basis"), m.get("confidence"), m.get("applied"),
                      "; rejection: " + m.get("rejection_reason", "") if m.get("rejection_reason") else ""))
    lines += ["", "### Non-merges and conflicts", ""]
    for m in result["main_result"].get("non_merge", []):
        lines.append("- NON-MERGE: " + json.dumps(m, ensure_ascii=False))
    for m in result["main_result"].get("conflicts", []):
        lines.append("- CONFLICT: " + json.dumps(m, ensure_ascii=False))
    lines += ["", "## Executed structured queries", ""]
    for q in queries:
        lines += ["### %s: %s" % (q["query_id"], q.get("description") or q["type"]), "",
                  "`%s` %s — %d nodes, %d edges; status=%s" % (q["type"], json.dumps(q["parameters"], ensure_ascii=False), q["result_count"]["nodes"], q["result_count"]["edges"], q["status"]), ""]
        for e in q["subgraph"]["edges"][:10]:
            lines.append("- `%s` %s —%s→ %s (%s)" % (e["id"], e.get("subject"), e.get("relation"), e.get("object"), e.get("assertion")))
        if not q["subgraph"]["nodes"] and not q["subgraph"]["edges"]:
            lines.append("- No results; this is not treated as a successful match.")
        lines.append("")
    v = result.get("verification", {})
    lines += ["## Verification", "", json.dumps(v, ensure_ascii=False, indent=2), "",
              "## Uncertainty", ""]
    lines += ["- " + str(x) for x in result.get("uncertainty", [])]
    lines += ["", "## Change log", ""] + ["- " + str(x) for x in result.get("change_log", [])]
    return "\n".join(lines) + "\n"


def previous_graph(path):
    g = read_json(path, {}) if path else {}
    return g if isinstance(g, dict) else {}


def cmd_finalize(args):
    work, output = args.work, args.output
    prep = read_json(os.path.join(work, "prepare.json"), {}) or {}
    draft = read_json(args.draft)
    if not isinstance(draft, dict):
        print(json.dumps({"status": "error", "reason": "graph_draft.json missing or invalid: " + args.draft}, ensure_ascii=False))
        return 2
    case = read_json(args.case, {}) if args.case else {}
    if not isinstance(case, dict):
        case = {}
    lookup, evidence_rows = load_evidence(work)
    papers = (read_json(os.path.join(work, "papers.json"), {}) or {}).get("papers", [])
    os.makedirs(output, exist_ok=True)
    previous = previous_graph(args.previous)
    prev_nodes, prev_edges = previous.get("nodes", []), previous.get("edges", [])
    raw_nodes, ref_to_group, decisions, nonmerge = prepare_nodes(draft, prev_nodes)
    json_key = lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True, default=str)
    decisions = unique_by(as_list(previous.get("merge_decisions")) + decisions, json_key)
    nonmerge = unique_by(as_list(previous.get("non_merge")) + nonmerge, json_key)
    conflicts = unique_by(as_list(previous.get("conflicts")) + as_list(draft.get("conflicts")), json_key)
    nodes, group_to_id, retained_nodes = assign_node_ids(raw_nodes, prev_nodes)
    ref_to_node = {ref: group_to_id[group] for ref, group in ref_to_group.items()}
    # Existing IDs may be used directly in delta edges.
    for n in nodes:
        ref_to_node[n["id"]] = n["id"]
    raw_edges = prepare_edges(draft, ref_to_node, nodes)
    edges = assign_edge_ids(raw_edges, prev_edges)
    nodes_out = [node_public(n, lookup) for n in nodes]
    edges_out = [edge_public(e, lookup) for e in edges]
    node_ids = {n["id"] for n in nodes_out}
    dangling = [e["id"] for e in edges_out if e.get("subject") not in node_ids or e.get("object") not in node_ids]
    incremental = {
        "enabled": bool(previous), "previous_graph": os.path.abspath(args.previous) if args.previous else None,
        "added_nodes": [n["id"] for n in nodes_out if n.get("added")],
        "added_edges": [e["id"] for e in edges_out if e.get("added")],
        "merged": [n["id"] for n in nodes_out if n.get("merged_previous")],
        "retained_nodes": [n["id"] for n in nodes_out if n.get("retained_from_previous")],
        "retained_edges": [e["id"] for e in edges_out if e.get("retained_from_previous")],
        "conflicting": conflicts,
        "stable_id_rule": "reuse stable_key from previous graph; otherwise append monotonically; never renumber retained IDs"
    }
    graph = {
        "schema_version": VERSION, "case_id": case.get("case_id") or prep.get("case_id") or draft.get("case_id"),
        "nodes": nodes_out, "edges": edges_out, "sources": papers,
        "merge_decisions": decisions, "non_merge": nonmerge,
        "conflicts": conflicts, "incremental": incremental,
        "position_semantics": "organizer JATS paragraph_id; PDF pages unavailable"
    }
    queries = run_queries(graph, draft.get("queries"))
    graph["queries"] = queries
    evidence_items = [e for n in nodes_out for e in n["evidence"]] + [e for e in edges_out for e in e["evidence"]]
    substantive = [n for n in nodes_out if n.get("substantive")] + [e for e in edges_out if e.get("substantive")]
    unsupported = [x["id"] for x in substantive if not any(e.get("verified") for e in x.get("evidence", []))]
    invalid_direction = [e["id"] for e in edges_out if not e.get("direction_verified", False)]
    invalid_assertion = [e["id"] for e in edges_out if e.get("assertion") not in ASSERTIONS]
    denied_merges = [m["decision_id"] for m in decisions if m.get("decision") == "merge" and not m.get("applied")]
    verification = {
        "evidence_total": len(evidence_items),
        "evidence_verified": sum(1 for e in evidence_items if e.get("verified")),
        "evidence_failed": sum(1 for e in evidence_items if not e.get("verified")),
        "substantive_items": len(substantive), "substantive_without_verified_evidence": unsupported,
        "nodes_total": len(nodes_out), "edges_total": len(edges_out),
        "dangling_edges": dangling, "invalid_direction_edges": invalid_direction,
        "invalid_assertion_edges": invalid_assertion, "rejected_or_unapplied_merges": denied_merges,
        "queries_executed": len(queries), "queries_with_results": sum(1 for q in queries if q["status"] == "ok"),
        "independent_sources": len(papers),
        "quote_rule": "exact normalized substring only in declared (source_id, paragraph_id); no global repair/fallback"
    }
    fields = contract_fields(case) or prep.get("contract_fields") or []
    uncertainty = [str(x) for x in as_list(draft.get("uncertainty"))]
    uncertainty.extend(str(x) for x in prep.get("warnings", []))
    if prep.get("status") != "ok":
        uncertainty.append("Material preparation incomplete; graph is an honest partial/blocked skeleton")
    if unsupported:
        uncertainty.append("Substantive nodes/edges lacking verified evidence: " + ", ".join(unsupported))
    if len(papers) < 2:
        uncertainty.append("Two independent papers were not recovered; root metadata was never assigned to the secondary paper")
    change_log = [str(x) for x in as_list(draft.get("change_log") or draft.get("changes"))]
    change_log.extend(["prepare: %d independent source(s), %d paragraph(s)" % (len(papers), len(evidence_rows)),
                       "finalize: %d/%d evidence records verified" % (verification["evidence_verified"], verification["evidence_total"]),
                       "queries: executed %d structured queries" % len(queries),
                       "alignment: %d merge decisions, %d non-merge records, %d conflicts" % (len(decisions), len(nonmerge), len(graph["conflicts"]))])
    if previous:
        change_log.append("incremental: %d added nodes, %d added edges, %d merged existing nodes" %
                          (len(incremental["added_nodes"]), len(incremental["added_edges"]), len(incremental["merged"])))
    status = str(draft.get("status") or "")
    if status not in {"complete", "partial", "blocked", "success"}:
        status = "complete" if prep.get("status") == "ok" and not unsupported and not dangling and not invalid_direction and not invalid_assertion else "partial"
    verification_problem = bool(unsupported or dangling or invalid_direction or invalid_assertion or
                                verification["evidence_failed"] or
                                any(e.get("verified") is False for e in evidence_items))
    if status in {"complete", "success"} and (verification_problem or not evidence_items or prep.get("status") != "ok"):
        status = "partial"
    if not evidence_rows:
        status = "blocked"
    result = {
        "case_id": graph["case_id"], "status": status, "main_result": graph,
        "sources": papers, "uncertainty": list(dict.fromkeys(uncertainty)),
        "change_log": change_log, "verification": verification,
        "output_contract": case.get("output_contract", case.get("outputContract", draft.get("output_contract")))
    }
    # Unknown output-contract fields pass through from the same-named draft key.
    contract_check = []
    for field in fields:
        if field not in result and field in draft:
            result[field] = draft[field]
        present = field in result and result[field] not in (None, "", [], {})
        contract_check.append({"field": field, "present": present,
                               "where": field if field in result else None})
        if field not in result:
            result[field] = None
            result["uncertainty"].append("Output-contract field %s not supplied by case or draft; explicit null" % field)
    verification["contract_total"] = len(fields)
    verification["contract_covered"] = sum(1 for x in contract_check if x["present"])
    result["contract_check"] = contract_check
    result["artifacts"] = {k: os.path.join(output, k) for k in
                           ("graph.json", "nodes.csv", "edges.csv", "queries.json", "graph.graphml", "notes.md", "verification.json")}
    write_json(os.path.join(output, "graph.json"), graph)
    render_csvs(graph, output)
    write_json(os.path.join(output, "queries.json"), {"queries": queries, "executed_by": "kg_pipeline.py", "count": len(queries)})
    graphml(graph, os.path.join(output, "graph.graphml"))
    notes = render_notes(result, queries)
    write_text(os.path.join(output, "notes.md"), notes)
    result["notes_markdown"] = notes
    failures = [{"owner": e.get("owner"), "source_id": e.get("source_id"), "paragraph_id": e.get("paragraph_id"),
                 "quote": e.get("quote"), "reason": e.get("reason")} for e in evidence_items if not e.get("verified")]
    verification_doc = {"case_id": result["case_id"], "status": status, "verification": verification,
                        "evidence_failures": failures, "contract_check": contract_check,
                        "uncertainty": result["uncertainty"]}
    write_json(os.path.join(output, "verification.json"), verification_doc)
    # Required runtime copy of this Skill's instructions, not a second bundled skill.
    skill_copy = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md")
    if os.path.isfile(skill_copy):
        write_text(os.path.join(output, "SKILL.md"), read_text(skill_copy))
    write_json(os.path.join(output, "result.json"), result)
    print(json.dumps({"status": status, "nodes": len(nodes_out), "edges": len(edges_out),
                      "evidence": "%d/%d" % (verification["evidence_verified"], verification["evidence_total"]),
                      "queries": len(queries), "output": os.path.abspath(output)}, ensure_ascii=False, indent=2))
    return 0 if status in {"complete", "success"} and evidence_items and not failures and not unsupported and not dangling and not invalid_direction and not invalid_assertion and all(x["present"] for x in contract_check) else 2


def cmd_query(args):
    graph = read_json(args.graph)
    if not isinstance(graph, dict):
        print("graph.json missing or invalid", file=sys.stderr)
        return 2
    spec_doc = read_json(args.queries, {}) if args.queries else {}
    specs = spec_doc.get("queries", spec_doc) if isinstance(spec_doc, dict) else spec_doc
    if isinstance(specs, dict):
        specs = [specs]
    results = run_queries(graph, specs if isinstance(specs, list) else [])
    doc = {"queries": results, "executed_by": "kg_pipeline.py query", "count": len(results)}
    write_json(args.output, doc)
    print(json.dumps({"queries": len(results), "with_results": sum(1 for q in results if q["status"] == "ok"),
                      "output": os.path.abspath(args.output)}, ensure_ascii=False, indent=2))
    return 0


def cmd_verify(args):
    result = read_json(args.result)
    if not isinstance(result, dict):
        print("result.json missing or invalid", file=sys.stderr)
        return 2
    v = result.get("verification", {})
    ok = (result.get("status") in {"complete", "success"} and v.get("independent_sources", 0) >= 2 and
          v.get("evidence_total", 0) > 0 and v.get("evidence_failed", 1) == 0 and
          not v.get("substantive_without_verified_evidence") and not v.get("dangling_edges") and
          not v.get("invalid_direction_edges") and not v.get("invalid_assertion_edges") and
          v.get("queries_executed", 0) >= 3 and v.get("contract_total", 0) == v.get("contract_covered", -1))
    print(json.dumps({"ok": ok, "status": result.get("status"), "verification": v}, ensure_ascii=False, indent=2))
    return 0 if ok else 2


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="Discover JATS JSON/XML and create evidence skeleton")
    p.add_argument("--case", default="/input/case.json")
    p.add_argument("--input", help="Override input directory (defaults to case directory)")
    p.add_argument("--work", default="/app/work")
    p.add_argument("--digest-chars-per-paragraph", type=int, default=2400)
    p.set_defaults(fn=cmd_prepare)
    f = sub.add_parser("finalize", help="Verify graph draft and export graph artifacts")
    f.add_argument("--work", default="/app/work")
    f.add_argument("--draft", default="/app/work/graph_draft.json")
    f.add_argument("--previous", help="Optional prior graph.json for stable incremental update")
    f.add_argument("--case", default="/input/case.json")
    f.add_argument("--output", default="/app/output")
    f.set_defaults(fn=cmd_finalize)
    q = sub.add_parser("query", help="Independently execute queries against graph.json")
    q.add_argument("--graph", default="/app/output/graph.json")
    q.add_argument("--queries", help="Optional JSON list or {queries:[...]}; defaults are generated")
    q.add_argument("--output", default="/app/output/queries.json")
    q.set_defaults(fn=cmd_query)
    v = sub.add_parser("verify", help="Check finalized verification counters")
    v.add_argument("--result", default="/app/output/result.json")
    v.set_defaults(fn=cmd_verify)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except (OSError, ValueError, ET.ParseError) as exc:
        print(json.dumps({"status": "error", "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
