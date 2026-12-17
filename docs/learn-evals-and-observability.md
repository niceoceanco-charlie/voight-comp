# Learn evals and observability with Voight Comp

The problem this solves: a tool like Gong gives you summaries, gets your business wrong, and gives you no way to fix it or to know whether it got better. Voight Comp is built around a loop:

```
run ──> look at what it did (observability) ──> correct it ──> measure (evals) ──> change something ──> run again
```

## The words, in plain terms

**Trace.** The full record of one job, like "synthesize this study": what went in, every model call it made, what came out, how long it took, what it cost. In Voight Comp, the **Runs** tab is a list of traces. In Langfuse, each run is a trace.

**Generation.** One call to a model inside a trace: the exact prompt (system and user), the exact answer, tokens and time. Open a run in the Runs tab to read them. This is the first place to look when an output is wrong: was the prompt missing something, or did the model ignore it?

**Score.** A number attached to a run. Some are checked by code (did the quote actually appear in the transcript?), some come from you (Good / Off), some from a judge model.

**Eval.** A repeatable test that produces scores, so you can compare before and after a change. Without one, "it seems better" is a feeling.

**Offline vs online evals.** Offline: a fixed set of inputs you rerun on purpose (the Evals tab). Online: scores on real use as it happens (your Good / Off ratings and the automatic quote checks on every run).

**Golden set.** Inputs with known right answers. Voight Comp has two small ones: 15 anonymizer cases (`evals/anonymization/cases.jsonl`) and a fixed study of three fictional recruiter interviews with the themes they should produce (`evals/synthesis/`). Start small; add a case every time you find a new failure.

**LLM-as-judge.** Using a model to grade another model's output, for things code can't check, like "does this insight actually follow from its quotes?" Judges are useful and fallible: a judge should usually be a different, stronger model than the one being graded, and you should spot-check its reasons.

**Settings fingerprint.** Every run records the prompt version, model, number of glossary terms and lessons. When a score moves, you can see what changed.

## The scores Voight Comp computes

| Score | What it checks | How |
|---|---|---|
| hide_recall | Share of private details the anonymizer hid | code, on the 15 cases |
| keep_precision | Share of words that should stay (your glossary terms) that stayed | code |
| quote_grounding | Share of quotes that really appear in the transcript | code, on every run |
| citation_validity | Share of insights that point to quotes that exist | code, on every run |
| evidence_coverage | Share of insights backed by 2 or more quotes | code, on every run |
| expected_theme_recall | Share of the fixed study's expected themes found | keyword match (crude on purpose, see below) |
| insight_support_judge | Are insights backed by their quotes, 1 to 5 | a judge model |
| correction_fix_rate | Share of your held-out corrections the new output now gets right | a judge model compares new output to your fix |

Today's numbers, on Linux with the built-in name finder: hide_recall 95% (one lone first name at the start of a sentence slips through), keep_precision 100%.

## How corrections make it better

1. In **Findings**, press **Correct** on anything wrong and write what it should have said. If it's a term it didn't know, add it to the glossary in the same form.
2. Two of every three corrections become **lessons**: they're added to every future prompt for that study ("Earlier you said X; the right version is Y").
3. Every third correction is held back as a **test**. It's never shown to the model.
4. Run the **Your corrections** eval on held-out tests. It reruns those items and a judge checks whether the new output now matches your fix. Then run it again with **Include lessons** unticked. The difference between the two scores is what your lessons are worth.

Holding some back matters: if the model sees the exact correction, of course it gets that item right. The held-out tests show whether it learned the pattern.

## No model vs local vs Claude

The **No model (scripts)** option uses classic text analysis, no AI:

- summaries and highlights: picks the most central sentences (TextRank)
- themes: groups words that appear together (topic modeling, NMF)
- tags: distinctive words (TF-IDF)
- sentiment: a word list (VADER)
- insights and opportunities: counts and templates, not interpretation

Run **Compare** in the Evals tab with all three ticked. Same transcripts, same scores, outputs side by side. What to look for:

- Scripts score perfectly on quote grounding and citations, because they only copy sentences. Those scores check honesty, not insight.
- Scripts' themes are word bags like "Hiring / managers / feedback". A model writes "Candidates trust companies that explain how screening works". That gap is what you're paying a model for.
- expected_theme_recall gives scripts partial credit just for using the right words. That's why keyword matching is crude, and why the judge score exists.
- Compare cost and time too. If a local model gets close to Claude on your studies, you keep everything on your Mac for free.

## Try this first

1. Load the demo (`uv run python -m voight_comp demo --run scripts`), open Evals, run **Anonymizer**. Open the result and read the one it missed.
2. Run **Compare** with No model and Ollama ticked. Read both columns.
3. In the demo study, correct three things in Findings, then run **Your corrections** twice, with and without lessons.
4. Open **Runs**, open the latest run, and read one prompt end to end. Find your glossary and lessons in it.
