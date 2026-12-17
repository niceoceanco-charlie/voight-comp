# Data model

One SQLite file, `data/voight.sqlite`. Open it with any SQLite tool to query it yourself.

| Table | Holds |
|---|---|
| studies | A set of sources you synthesize together, with its context and instructions |
| glossary | Your terms: meaning, other names, what not to confuse it with. Kept un-anonymized |
| custom_terms | Words you told the anonymizer to always hide or always keep |
| transcripts | Each source: raw text, anonymized text, approval, media kind and file, source kind, link, publish date |
| redactions | Each thing the anonymizer found, its token, and whether you kept it hidden |
| summaries, highlights | Per-source results; highlights carry their quote and a grounding score |
| themes, insights, opportunities | Study-level results, each insight linked to highlight ids |
| ratings, corrections | Your Good / Off and your corrections, with lesson or test split |
| runs, llm_calls | Every job and every model call: prompts, answers, tokens, time, cost, scores, settings |

## Podcast batches

The later plan is to have a search agent find HR and recruiting podcasts and feed them in. That already fits:

- `transcripts.source_kind` is `interview`, `podcast` or `other`. Pick it in the Sources tab or pass it with an upload.
- `transcripts.source_url` keeps the episode link; `published_at` keeps its date (filled in automatically for podcast and video links), so findings can be sorted by how recent they are.
- `uv run python -m voight_comp add <study number> <link> <link> ...` adds a batch (links are marked as podcasts; `uv run python -m voight_comp studies` lists study numbers) from the command line, which is how another tool would call it.

Public podcasts don't hold private data, but they still go through the anonymizer; approve them on the Review screen as usual.
