# Voight Comp

A research synthesis tool that runs on your own computer. Add interview transcripts, voice memos, videos, pictures or podcast links; Voight Comp turns them into text, hides names and private details, lets you check what it hid, and only then asks a model for summaries, insights, themes and opportunities.

Named after the Voight-Kampff test in *Blade Runner* and the compact cassette ("comp" for compilation tape).

## What it does

- **Bring anything.** Transcripts (.txt, .md, .vtt, .srt, .docx, .csv, .json), many at once. Voice memos and video become text with Whisper on your machine. Pictures get described by a small local vision model. Links: web pages become text; podcast and video links (YouTube, Apple Podcasts, SoundCloud and others) are downloaded and transcribed.
- **Anonymize first, always.** Names, companies, places, emails, phones, addresses, IDs and links are swapped for tokens like `[PERSON_1]` before any model sees the text. You review every change on the Review screen and approve the transcript. Nothing unapproved can reach a model; the code checks this before every call.
- **Synthesis.** Per-transcript summaries and highlight quotes, then themes, insights and "How might we" opportunities across the study, each tied to the quotes behind it. Ask questions across a study. Export a Markdown report.
- **Pick the model.** Claude (Opus, Sonnet, Haiku), any local model in Ollama, or **No model**, which uses classic text-analysis scripts. Switch in the header.
- **It learns your business.** Each study has context, instructions and a glossary of your terms. When an output is wrong, press **Correct** and say what it should have said. Corrections become lessons in every future prompt, and some are held back as tests, so you can measure whether it actually learned.
- **See and measure everything.** Every model call is saved with its prompt, answer, tokens, time and cost (Runs tab), and sent to Langfuse if you set it up. The Evals tab scores the anonymizer, a fixed test study, your own corrections, and a side-by-side comparison of no model vs local vs Claude.

## Privacy flow

```
your file ──> text (on your machine) ──> anonymize ──> you review and approve ──> model
                Whisper, vision model       names → [PERSON_1]                  Claude, Ollama or scripts
```

With Ollama or No model, nothing leaves your computer. With Claude, only the approved, anonymized text is sent. Originals stay in `data/`, which git ignores.

## Get started on a Mac

Full steps, with every click, are in [docs/setup-mac-mini.md](docs/setup-mac-mini.md). The short version, in Terminal:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # installs uv, then close and reopen Terminal
git clone https://github.com/niceoceanco-charlie/voight-comp.git
cd voight-comp
uv sync
uv run voight serve
```

Then open http://localhost:8787. Try it with no setup at all: pick **No model** in the header, or run `uv run voight demo --run scripts` first to load three fictional interviews.

## Docs

- [Setup on a Mac mini](docs/setup-mac-mini.md): install, Ollama, Claude, Langfuse, memory and storage limits.
- [Learn evals and observability](docs/learn-evals-and-observability.md): what traces, scores and evals are, in plain words, and how they tie to making outputs better.
- [How it compares](docs/parity.md) to Dovetail, Condens and Marvin, and what isn't built yet.
- [Data model](docs/data-model.md): the tables, and how batches of podcast transcripts fit.

## Command line

```bash
uv run voight serve                        # the app
uv run voight demo --run scripts           # load the demo study and run it
uv run voight studies                      # list studies and their numbers
uv run voight add 1 a.txt b.m4a https://example.com/episode   # add to study 1
uv run voight eval anonymize               # score the anonymizer
uv run voight eval synthesis --provider ollama
uv run voight eval compare --models scripts,ollama,anthropic:claude-sonnet-5-5
uv run voight eval corrections --study 1 --provider ollama --judge anthropic
uv run pytest                              # the test suite
```

## License

MIT. See [LICENSE](LICENSE).
