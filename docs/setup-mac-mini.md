# Setup on a Mac mini (M4, 16 GB)

These steps are written for a 2024 Mac mini with an M4 chip and 16 GB of memory on macOS Tahoe. They were written from the tools' own install instructions; the app itself was run on Linux, not yet on a Mac. Anything marked *(check on your screen)* depends on how an app looks today.

## 1. Install uv (runs the Python code)

1. Open **Terminal** (Spotlight: press **Cmd + Space**, type `Terminal`, press **Return**).
2. Paste this and press **Return**:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```
3. Quit Terminal (**Cmd + Q**) and open it again, so it finds `uv`.

## 2. Get Voight Comp

In Terminal:

```bash
cd ~/Documents
git clone https://github.com/niceoceanco-charlie/voight-comp.git
cd voight-comp
uv sync
```

If macOS asks to install the **Command Line Developer Tools** when you run `git`, click **Install**, wait, then run the `git clone` line again.

`uv sync` downloads the Python packages, including the English name finder (about 13 MB) and the Mac speech-to-text package (mlx-whisper).

## 3. Start it

```bash
uv run voight serve
```

Open **http://localhost:8787** in your browser. Leave Terminal open while you use it; press **Ctrl + C** there to stop it.

To try it before setting up any model: run `uv run voight demo --run scripts` once (in a second Terminal window, from the same folder), then reload the page and pick **Demo: job seekers and screening software** in the study menu.

## 4. Local models with Ollama

1. Download Ollama from **ollama.com** and open it. A llama icon appears in the menu bar.
2. In Terminal, download the two models Voight Comp uses:
   ```bash
   ollama pull qwen3:8b      # text model, about 5 GB
   ollama pull gemma3:4b     # pictures, about 3 GB
   ```
3. Reload Voight Comp. The **Ollama** light in the header turns on, and **Ollama** appears in the model menu.

Why these: on 16 GB, a 7 to 8 billion parameter text model is the largest that runs well next to macOS and your other apps. `qwen3:8b` follows the JSON format Voight Comp asks for. If it's slow, try `ollama pull qwen3:4b` and pick it in the model menu.

## 5. Claude (optional)

Pick one:

- **Sign in (easiest):** in Terminal, run `ant auth login` and follow the browser page. That uses a Claude Console account, which is separate from your claude.ai account. If `ant` isn't found, use the key instead.
- **API key:** go to **console.anthropic.com**, then **API Keys**, then **Create Key** *(check on your screen)*. In the `voight-comp` folder, copy `.env.example` to a new file named `.env` and paste the key after `ANTHROPIC_API_KEY=`.

Restart Voight Comp (Ctrl + C, then `uv run voight serve`). The **Claude** light turns on. Claude costs money per use; the Runs tab shows the cost of every call.

## 6. Langfuse (optional, for learning observability)

Voight Comp saves every call in its own Runs tab, so Langfuse is extra. It's worth it to learn the tool teams use.

- **Langfuse Cloud (quickest):** sign up at **cloud.langfuse.com**, create a project, open **Settings**, then **API Keys**, then **Create new API keys** *(check on your screen)*. Put the three values in `.env`:
  ```
  LANGFUSE_PUBLIC_KEY=pk-lf-...
  LANGFUSE_SECRET_KEY=sk-lf-...
  LANGFUSE_BASE_URL=https://cloud.langfuse.com
  ```
  Note: with Langfuse Cloud, the anonymized prompts and answers are stored on Langfuse's servers.
- **On your Mac:** Langfuse can run locally with Docker. That uses several more GB of memory, so only run it when you aren't also running Ollama on a big job.

Restart Voight Comp. Each run then shows up in Langfuse as a trace with its scores.

## Memory: what fits in 16 GB

| Job | Memory it uses |
|---|---|
| qwen3:8b with a 16K context | about 6 GB |
| Whisper large-v3-turbo (speech to text) | about 2 GB |
| gemma3:4b (pictures) | about 4 GB, unloaded a minute after use |
| macOS, browser, Voight Comp | about 4 to 5 GB |

Voight Comp runs one heavy job at a time (one recording or picture after another) so these don't pile up. Close Ableton during a big batch: it can use several GB by itself, and the Mac will slow down if memory runs out.

## Storage

Everything lives in the `data` folder inside `voight-comp`.

| Source | About |
|---|---|
| 1 hour voice memo (m4a) | 30 to 60 MB |
| 1 hour video | 0.5 to 1.5 GB |
| 1 hour podcast link (audio only is downloaded) | 30 to 100 MB |
| Text of a 1 hour interview | under 100 KB |

The header shows how much space media uses and how much is free. To delete originals once they're turned into text, set `VOIGHT_KEEP_MEDIA=no` in `.env`. The largest single upload is 2 GB; change `VOIGHT_MAX_UPLOAD_MB` to adjust.

## Speed (rough, not measured on your Mac)

- Speech to text with Whisper turbo on an M4: usually several times faster than real time, so an hour of audio takes minutes, not an hour. The first run downloads the Whisper model (about 1.6 GB) once.
- qwen3:8b summary of one interview: tens of seconds to a few minutes, depending on length.

## Testing your own transcript

Test your real transcripts on your Mac, in this app. Don't upload them to a Claude chat: a chat sends the raw text to a cloud model before anything is anonymized. In Voight Comp, add the file, check the Review screen, approve, then run with **Ollama** first.

## Limits worth knowing

- **No speaker labels from audio.** Whisper writes what was said, not who said it. Transcripts you already have keep their speaker labels.
- **The name finder misses some names**, most often a lone first name at the start of a sentence. That's why the Review screen exists: read it before you approve. The anonymizer eval shows what it misses.
- **Links behind a sign-in** (Zoom, Gong, private Google Docs) can't be fetched. Download the file and add it instead.
