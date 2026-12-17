# How Voight Comp compares

Compared with what Dovetail, Condens and Marvin offer for synthesis, from their public product pages as of December 2026 (not from using them side by side).

| | Dovetail / Condens / Marvin | Voight Comp |
|---|---|---|
| Upload transcripts, batches | yes | yes |
| Audio and video to text | yes, in their cloud | yes, on your machine (Whisper) |
| Pictures | as attachments | described by a local vision model, then treated as text |
| Links | some imports | web pages, and podcast or video links transcribed |
| Summaries, highlights, tags | yes | yes, every quote checked against the transcript |
| Themes, insights | yes | yes, each tied to its quotes |
| Opportunities ("How might we") | partly | yes |
| Ask questions across a study | yes | yes |
| Anonymize before AI | partly, or not at all | always, with a review screen; nothing unapproved can reach a model |
| Choose the model, run locally | no | Claude, any Ollama model, or no model |
| Teach it your terms | limited | glossary, context, corrections that become lessons |
| See every prompt and answer | no | yes, Runs tab and Langfuse |
| Evals | no | anonymizer, fixed study, your corrections, model comparison |

## Not built yet

- Speaker labels for audio (diarization). Whisper gives text without who said it.
- Several people working in the same study, sign-in and sharing.
- Drag-and-drop affinity boards and manual tagging of highlights.
- Video clips and highlight reels.
- Imports from Zoom, Gong, Google Drive and other tools that need a sign-in.
- Search across all studies.
