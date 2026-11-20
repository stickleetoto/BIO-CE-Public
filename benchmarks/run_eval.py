# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Score BIO CE's search and duplicate checks on the synthetic evaluation set (``eval_dataset.py``).

    python benchmarks/run_eval.py [--json out.json] [--label name]

Search: every memory goes into a fresh store in a temporary folder (never the user's data). Each query runs the way
the product runs it: a message to an AI through the prompt hook's word picking (``host_hooks._terms``), keywords
straight to ``SQLiteMemoryStore.search``. Recall@5 is the share of a query's answers in the first five results, MRR
the mean of 1 / the rank of the first answer (0 when none is in the first ten).

Pairs: each labelled pair goes through the product's own checks, unchanged:
- duplicate (adding a memory updates the similar one instead; ``decide_create`` and ``similar_curated``),
- merge (two inbox items grouped into one suggestion; ``CurationService._rules``),
- same topic (not ``different_fact``: a review is shown as a change of the same memory),
- update (an inbox item suggested as a change to a curated memory).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_dataset import memories, pairs, queries  # noqa: E402

from bio_ce.core.models import MemoryScope, SourceProvenance  # noqa: E402
from bio_ce.curation import MERGE_THRESHOLD, TOPIC_THRESHOLD, UPDATE_LOW, topic_overlap  # noqa: E402
from bio_ce import memory_policy  # noqa: E402
from bio_ce.host_hooks import _terms  # noqa: E402
from bio_ce.memory_policy import DUPLICATE_THRESHOLD, normalize, similarity  # noqa: E402
from bio_ce.storage.sqlite_store import SQLiteMemoryStore  # noqa: E402

SCOPE = MemoryScope("bio-ce-eval", "default")
SOURCE = SourceProvenance("fixture", "eval:synthetic")
SEARCH_AT = "2026-11-19T00:00:00Z"


def search_scores(store: SQLiteMemoryStore) -> dict:
    by_segment: dict[str, list[tuple[float, float]]] = {}
    misses: list[dict] = []
    for query in queries():
        text = " ".join(_terms(query.text, limit=16)) if query.style == "prompt" else query.text
        hits = store.search(SCOPE, text, limit=10, valid_at=SEARCH_AT)
        ranked = [hit.memory_id.removeprefix("mem_eval_") for hit in hits]
        relevant = set(query.relevant)
        recall = len(relevant & set(ranked[:5])) / len(relevant)
        first = next((index for index, key in enumerate(ranked, start=1) if key in relevant), None)
        reciprocal = 0.0 if first is None else 1.0 / first
        segment = "recency" if query.note == "recency" else f"{query.lang}-{query.style}"
        by_segment.setdefault(segment, []).append((recall, reciprocal))
        by_segment.setdefault("all", []).append((recall, reciprocal))
        if first != 1:
            misses.append({"query": query.text, "searched": text, "want": sorted(relevant), "got": ranked[:5]})
    table = {segment: {"n": len(rows), "recall@5": round(sum(r for r, _ in rows) / len(rows), 4),
                       "mrr": round(sum(m for _, m in rows) / len(rows), 4)}
             for segment, rows in sorted(by_segment.items())}
    return {"segments": table, "not_first": misses}


def _text(side: tuple[str, str]) -> str:
    return f"{side[0]}\n{side[1]}"


def decisions(left: tuple[str, str], right: tuple[str, str]) -> dict[str, bool]:
    a, b = _text(left), _text(right)
    score = similarity(a, b)
    overlap = topic_overlap(a, b)
    if hasattr(memory_policy, "said_inside"):  # the product's own check (night 2026-11-19 on)
        contained = memory_policy.said_inside(left[1], b) or memory_policy.said_inside(right[1], a)
    else:
        contained = normalize(left[1]) in normalize(b) or normalize(right[1]) in normalize(a)
    return {
        "duplicate": score >= DUPLICATE_THRESHOLD or contained,
        "merge": score >= MERGE_THRESHOLD and overlap >= TOPIC_THRESHOLD,
        "same_topic": overlap >= TOPIC_THRESHOLD,
        "update": UPDATE_LOW <= score < DUPLICATE_THRESHOLD and overlap >= TOPIC_THRESHOLD,
    }


TRUTH = {
    "duplicate": {"dup"},
    "merge": {"dup"},
    "same_topic": {"dup", "same_topic"},
    "update": {"same_topic"},
}


def pair_scores() -> dict:
    counts = {name: {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "fp_different_topic": 0} for name in TRUTH}
    by_note: dict[str, dict[str, int]] = {}
    wrong: list[dict] = []
    v043 = []
    for pair in pairs():
        made = decisions(pair.left, pair.right)
        for name, positive_labels in TRUTH.items():
            truth = pair.label in positive_labels
            key = ("tp" if truth else "fp") if made[name] else ("fn" if truth else "tn")
            counts[name][key] += 1
            if key == "fp" and pair.label == "different":
                counts[name]["fp_different_topic"] += 1  # the harmful kind: two different facts taken as one
            if key in ("fp", "fn") and name in ("duplicate", "merge", "same_topic"):
                wrong.append({"check": name, "error": key, "label": pair.label, "left": pair.left[1],
                              "right": pair.right[1], "note": pair.note})
        if pair.note == "v043-fp":
            v043.append({"left": pair.left[1], "right": pair.right[1],
                         "positives": [name for name, value in made.items() if value]})
        if pair.label == "dup":
            note = pair.note or "formal"
            row = by_note.setdefault(note, {"n": 0, "duplicate": 0, "merge": 0})
            row["n"] += 1
            row["duplicate"] += made["duplicate"]
            row["merge"] += made["merge"]
    table = {}
    for name, c in counts.items():
        precision = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 1.0
        recall = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 1.0
        table[name] = {**c, "precision": round(precision, 4), "recall": round(recall, 4)}
    return {"checks": table, "dup_recall_by_style": by_note,
            "v043_false_positives": sum(bool(row["positives"]) for row in v043), "v043_pairs": v043,
            "wrong": wrong}


def _search_run(data, *, title_is_text: bool) -> dict:
    """``title_is_text``: every memory's title is its whole text, the shape imports and many AI-saved memories
    have, so a short title can't carry the match."""
    with tempfile.TemporaryDirectory(prefix="bio-ce-eval-") as folder:
        store = SQLiteMemoryStore(Path(folder) / "memories.sqlite3")
        try:
            for memory in data:
                title = memory.content[:512] if title_is_text else memory.title
                store.add(SCOPE, memory_id=memory.memory_id, title=title, content=memory.content,
                          source=SOURCE, recorded_at=memory.recorded_at)
            started = time.perf_counter()
            search = search_scores(store)
            search["seconds"] = round(time.perf_counter() - started, 3)
        finally:
            store.close()
    return search


def run() -> dict:
    data = memories()
    search = _search_run(data, title_is_text=False)
    search_text_titles = _search_run(data, title_is_text=True)
    sizes = {"memories": len(data), "queries": len(queries()), "pairs": len(pairs()),
             "pair_labels": {label: sum(p.label == label for p in pairs()) for label in ("dup", "same_topic",
                                                                                          "different")},
             "banmal_memories": sum(m.kind == "banmal" for m in data),
             "banmal_pairs": sum(p.note == "banmal" for p in pairs())}
    return {"sizes": sizes, "search": search, "search_title_is_text": search_text_titles, "pairs": pair_scores()}


def load_dataset(path: str | Path) -> tuple:
    """An outside evaluation set (a JSON file kept out of the repository, owner 2026-11-19) in the shapes above:
    memories ``{key, title, content, recorded_at, lang, style}``, queries ``{text, relevant, lang, style, note}``,
    pairs ``{left: [title, content], right: [...], label, note}``."""
    from types import SimpleNamespace

    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    data = [SimpleNamespace(memory_id=f"mem_eval_{m['key']}", title=m["title"], content=m["content"],
                            recorded_at=m["recorded_at"], kind=m.get("style", "")) for m in raw["memories"]]
    asked = [SimpleNamespace(text=q["text"], relevant=tuple(q["relevant"]), lang=q.get("lang", ""),
                             style=q.get("style", "keywords"), note=q.get("note") or None) for q in raw["queries"]]
    labelled = [SimpleNamespace(left=tuple(p["left"]), right=tuple(p["right"]), label=p["label"],
                                note=p.get("note") or None) for p in raw["pairs"]]
    missing = {key for q in asked for key in q.relevant} - {m["key"] for m in raw["memories"]}
    if missing:
        raise ValueError(f"queries name memories the set does not have: {sorted(missing)[:5]}")
    return data, asked, labelled


def main() -> None:
    global memories, queries, pairs
    parser = argparse.ArgumentParser()
    parser.add_argument("--json")
    parser.add_argument("--label", default="run")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--dataset", help="an outside set (JSON) instead of eval_dataset.py")
    args = parser.parse_args()
    if args.dataset:
        loaded = load_dataset(args.dataset)
        memories, queries, pairs = (lambda: loaded[0]), (lambda: loaded[1]), (lambda: loaded[2])
    result = {"label": args.label, **run()}
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["sizes"], ensure_ascii=False))
    for mode in ("search", "search_title_is_text"):
        for segment, row in result[mode]["segments"].items():
            print(f"{mode:20} {segment:12} n={row['n']:3} recall@5={row['recall@5']:.3f} mrr={row['mrr']:.3f}")
    for name, row in result["pairs"]["checks"].items():
        print(f"pairs  {name:10} P={row['precision']:.3f} R={row['recall']:.3f} "
              f"tp={row['tp']} fp={row['fp']} (different topic {row['fp_different_topic']}) fn={row['fn']} "
              f"tn={row['tn']}")
    print("v0.4.3 false positives:", result["pairs"]["v043_false_positives"])
    print("dup recall by style:", json.dumps(result["pairs"]["dup_recall_by_style"], ensure_ascii=False))
    if args.verbose:
        for mode in ("search", "search_title_is_text"):
            for miss in result[mode]["not_first"]:
                print("MISS", mode, json.dumps(miss, ensure_ascii=False))
        for row in result["pairs"]["wrong"]:
            print("WRONG", json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
