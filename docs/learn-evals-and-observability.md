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

## Compare models, with a judge

**Evals > Compare models on your transcripts** runs the same approved transcripts through each model you tick: No model (scripts), a model on your Mac through Ollama (Qwen), and Claude (Haiku, Sonnet, Opus, Fable). Each model writes summaries, themes, insights and opportunities. Nothing is saved over your study's own results. Every model run is its own trace in Langfuse.

Then two kinds of grading:

1. **Code checks** (free, exact): are quotes word for word in the transcript, does every theme have at least two quotes, do citations point at real quotes, how many quotes got used.
2. **A judge model** (Claude Fable 5.2 by default) grades every output from 1 to 5 on a written rubric:
   - **Theme support:** each theme is backed by quotes that actually say it.
   - **Insight support:** each insight follows from its quotes and isn't a stretch.
   - **Coverage:** the important things in the transcripts show up.
   - **Specificity:** says something you could act on, not "users want a better experience".
   - **Glossary use:** uses your study's terms the way your glossary defines them.

The judge sees the outputs as A, B, C in a random order, never the model names. Its grades go onto each model's trace in Langfuse as scores named `judge_theme_support`, `judge_coverage` and so on (scaled 0 to 1), plus `judge_average`.

**Judges have biases.** Fable is a Claude model, so it may favor Claude's writing, and judges in general tend to favor longer answers. Hiding the names helps but doesn't remove that.

**So you spot-check the judge.** Open a comparison, read a grade and its reason, and press **Agree** or **Disagree**. Voight Comp keeps a running rate ("you agreed with the judge on 7 of 10 grades"), and sends each answer to Langfuse as `human_agrees_with_judge`. If you agree most of the time, you can trust the judge to score changes for you. If not, fix the rubric before trusting its numbers.

**Cost.** Before a run the app shows a rough guess. After the run, the cost shown comes from the token counts Claude reports for each call, times the price per token. Local models and No model are free.

**Spend cap.** Set a dollar cap per 24 hours next to the Compare button (default $5; 0 turns it off). Any Claude call stops once the last 24 hours of Claude calls reach it.

### What to look for

- Scripts score perfectly on quote checks, because they only copy sentences. Those checks test honesty, not insight. The judge's specificity and insight scores show the gap.
- If Qwen on your Mac gets close to Opus on your own transcripts, you keep everything local for free.
- Each improvement to the No model mode gets scored by the same judge, so you can see whether it closed the gap.

## Try this first

1. Load the demo (`uv run python -m voight_comp demo --run scripts`), open Evals, run **Anonymizer**. Open the result and read the one it missed.
2. Run **Compare models** with No model and Ollama ticked, judge set to No judge. Read the columns. Then, when you're ready to spend a few cents, tick Opus with Fable as judge, and agree or disagree with three of its grades.
3. In the demo study, correct three things in Findings, then run **Your corrections** twice, with and without lessons.
4. Open **Runs**, open the latest run, and read one prompt end to end. Find your glossary and lessons in it.
