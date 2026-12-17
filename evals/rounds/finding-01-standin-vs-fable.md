# Finding 1: the stand-in judge was far too lenient

Dec 17, 2026. The first Compare graded by Claude Fable 5.2, run on Charlie's Mac mini.

| | Stand-in rules judge (round 6) | Claude Fable 5.2 (Compare on the Mac) |
|---|---|---|
| No model (scripts), judge average | **4.6** | **1.6** |
| Theme support | 5 | 1 |
| Insight support | 5 | 1 |
| Coverage | 5 | 2 |
| Specificity | 4 | 2 |
| Glossary use | 4 | 2 |

Same code (dev at 42f035e). The runs differ in transcripts: the stand-in graded the fictional test set (4 working
transcripts), Fable graded one demo transcript (1,533 characters) next to Qwen (3.2) and Claude Haiku 5.5 (4.8).
Fable's judge call cost $0.0989.

## What Fable saw that the rules couldn't

- Themes are word co-occurrence clusters, not patterns: "Reach follow and priya" puts a ghosting complaint with
  the participant's phone-number sign-off.
- Insights only count ("1 of the transcripts bring up..."); the tone labels add nothing.
- Opportunities say nothing ("How might we address reach follow?").
- Coverage misses referrals, "half the time ghosted" and the cost of waiting.
- The glossary shows up only as a tacked-on tag.

## What this means

- Rules can check form (filler words, templates, quote counts). They can't tell whether a theme is a real pattern,
  so the stand-in rewarded changes that looked tidier without saying more. Rounds 1 to 6 measured the stand-in, not
  quality.
- From here, keep or revert decisions on no-model mode use Fable. The stand-in stays only as a free smoke test that
  a round runs end to end.
- Cheap check worth keeping: grade a small, frozen set with the real judge before trusting any free proxy.
