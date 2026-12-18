<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Search measurement (manual run only)

How often an AI tool finds the memory a question needs. Not part of the pytest suite (no file here starts with
`test_`), and no CI job runs it.

```powershell
# synthetic data and the 20 example questions (checks that the harness runs)
python -I tests\host_harness\search_eval\search_eval.py --example --out search-eval-example.json
# your own questions, over a COPY of a data folder (the folder given is copied again first and only read)
python -I tests\host_harness\search_eval\search_eval.py --data <copy of BIO-CE\data> --questions my-questions.jsonl --out report.json
```

Run it with this checkout's Python (`.venv\Scripts\python.exe`) so it uses this version of BIO CE.

## What it measures

- `top5_rate`: the question as it is, searched once (`bio_memory_search`, limit 5) — share of questions whose
  expected memory is among the 5.
- `within_3_rate`: what an AI tool is told to do, at most three calls — search the question; when nothing is found,
  `bio_memory_list` (same space); then search once more with the question's `other_words` — share of questions whose
  expected memory turns up. On a server without `bio_memory_list` (before v1.1 B) that step is skipped and the report
  says `list_step: skipped`. The list step counts only when the expected memory is among the 20 it lists (newest
  change first); with the 20 example memories it lists them all, so the example's `within_3_rate` says nothing.
- `by_kind`: both numbers for each `kind` of question.

## Question file (JSON Lines, UTF-8)

One question per line; lines starting with `#` are ignored.

| Field | Needed | Meaning |
|---|---|---|
| `id` | yes | Your name for the question (`q01`) |
| `question` | yes | The question as a person would ask it |
| `expected` | yes | List of memory ids (`mem_…`) that answer it; any one of them counts |
| `space` | no | A space name to search in (omit: every space the connection may read except Personal, ranked together, as the tools do) |
| `other_words` | no | List of other wordings; the first one is the "search again with other words" step |
| `kind` | no | Your label for grouping: `exact`, `spelling` (English/Korean spelling of a name), `wording` (same meaning, other words), `question` (a natural question), or your own |

Example:

```json
{"id": "q02", "kind": "spelling", "question": "노바포지 아트 방향", "expected": ["mem_0123456789abcdef0123456789abcdef"], "other_words": ["NOVAFORGE art"]}
```

In `example_questions.jsonl` the `expected` values are keys of `example_memories.jsonl` (`m01`…), turned into ids
when the synthetic folder is made.

## Your own data

Use a copy of the data folder (BIO CE → Settings → Backup, then restore the backup into a scratch folder, or copy
the folder while BIO CE and every AI tool are closed). The harness copies the folder you give it once more into a
temporary folder and makes a read-only connection there; the folder you give is not changed. Memory text is never
printed — the report lists ids, counts and whether each question was found.
