"""Command line: `voight serve`, `voight eval ...`, `voight demo`."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config, db


def _print_scores(result: dict) -> None:
    print(f"\n{result['kind']} eval, run {result['run_id']} ({result.get('provider')} {result.get('model')})")
    for k, v in result["scores"].items():
        print(f"  {k:32s} {v}")
    print(f"  saved: data/eval-results/{result['file']}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="voight", description="Voight Comp: local-first research synthesis.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Start the app at http://localhost:8787")
    s.add_argument("--port", type=int, default=int(config.get("VOIGHT_PORT", "8787")))
    s.add_argument("--host", default=config.get("VOIGHT_HOST", "127.0.0.1"))

    d = sub.add_parser("demo", help="Add a demo study with fictional transcripts")
    d.add_argument("--run", default="", help="Also summarize and synthesize with this provider (scripts, ollama, anthropic)")

    e = sub.add_parser("eval", help="Run an eval")
    e.add_argument("kind", choices=["anonymize", "synthesis", "corrections", "compare"])
    e.add_argument("--models", default="scripts,ollama,anthropic",
                   help="For compare: comma-separated, like scripts,ollama:qwen3:8b,anthropic:claude-opus-5-5")
    e.add_argument("--provider", default="scripts", help="scripts (no model), ollama or anthropic")
    e.add_argument("--model", default=None)
    e.add_argument("--judge", default=None, help="Provider for the judge (default: same as --provider)")
    e.add_argument("--judge-model", default=None)
    e.add_argument("--study", type=int, default=None, help="Study id (corrections eval)")
    e.add_argument("--split", default="test", choices=["test", "lesson", "all"])
    e.add_argument("--no-lessons", action="store_true", help="Leave past corrections out of the prompt (a baseline)")

    sub.add_parser("studies", help="List studies and their ids")

    a = sub.add_parser("add", help="Add transcript files or links to a study")
    a.add_argument("study", type=int)
    a.add_argument("items", nargs="+", help="Files or https:// links")

    lp = sub.add_parser("loop", help="The improvement loop: run a round, see the scoreboard")
    lp.add_argument("action", choices=["round", "status", "backlog", "fetch", "hide"])
    lp.add_argument("word", nargs="?", default="", help="For hide: the name to hide in every source of the test set")
    lp.add_argument("--change", default="", help="What you changed since the last round, in a few words")
    lp.add_argument("--judge", default=None, help="Override the frozen judge, e.g. standin or anthropic:claude-fable-5-2")
    lp.add_argument("--testset", default=None, help="Test set name in evals/testsets (default from evals/loop.json)")

    args = ap.parse_args(argv)
    db.init()

    if args.cmd == "serve":
        import uvicorn

        print(f"Voight Comp is running. Open http://localhost:{args.port} in your browser. Press Control-C to stop.")
        uvicorn.run("voight_comp.server:app", host=args.host, port=args.port, log_level="warning")
    elif args.cmd == "demo":
        from . import pipeline

        sid = load_demo()
        print(f"Added demo study {sid}.")
        if args.run:
            with db.session() as conn:
                ids = [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ?", (sid,))]
            for tid in ids:
                pipeline.approve(tid)
                pipeline.summarize(tid, args.run)
            pipeline.synthesize(sid, args.run)
            print("Summarized and synthesized. Open the app to look.")
    elif args.cmd == "eval":
        from . import evals

        if args.kind == "anonymize":
            _print_scores(evals.eval_anonymize())
        elif args.kind == "compare":
            out = evals.compare(args.models.split(","), args.judge, args.judge_model)
            names = sorted({k for r in out["rows"] for k in r["scores"]})
            print("\n" + "model".ljust(36) + "".join(n[:18].rjust(20) for n in names))
            for r in out["rows"]:
                label = f"{r['provider']} {r['model']}"[:35].ljust(36)
                if r["error"]:
                    print(label + "  failed: " + r["error"][:100])
                else:
                    print(label + "".join(str(r["scores"].get(n, "")).rjust(20) for n in names))
        elif args.kind == "synthesis":
            _print_scores(evals.eval_synthesis(args.provider, args.model, args.judge, args.judge_model))
        else:
            if not args.study:
                sys.exit("Add --study <id>. `voight studies` lists them.")
            _print_scores(evals.eval_corrections(args.study, args.provider, args.model, args.judge, args.judge_model,
                                                 args.split, not args.no_lessons))
    elif args.cmd == "loop":
        from . import loop

        if args.action == "fetch":
            from . import podcast_fetch

            name = args.testset or loop.settings()["testset"]
            from . import compare

            total, by_split, failed = 0, {"working": 0, "held_out": 0}, 0
            for r in podcast_fetch.fetch_all(loop.testset(name)):
                if r.get("error"):
                    failed += 1
                    print(f"  FAILED  {r['title']}: {r['error']}")
                else:
                    total += r["chars"]
                    by_split[r["split"]] = by_split.get(r["split"], 0) + r["chars"]
                    print(f"  {r['chars']:>6,} characters  {r['split']:<8}  {r['title']}  ({r['how']})")
            print(f"Saved to data/podcasts/ (git ignores it). {total:,} characters in all.")
            cfg = loop.settings()
            est = sum(compare.estimate_cost(c, cfg["specs"], cfg["judge"]) for c in by_split.values() if c)
            print(f"One round on this set with the {cfg['judge']} judge: about ${est:.2f} (estimate, nothing spent).")
            if not failed:
                replaced = loop.refresh_sources(name)
                loop.study_for(name)
                if replaced is None:
                    print(f"Kept the study's own copies: a round already used them, and changing them now would make "
                          f"rounds incomparable.")
                elif replaced:
                    print(f"Replaced {replaced} copies in the study 'Loop test set: {name}' (no round has used them yet). "
                          f"Approve each one again on its Review screen.")
                else:
                    print(f"Added to the study 'Loop test set: {name}'. Approve each one on its Review screen before a round.")
        elif args.action == "hide":
            from . import pipeline

            name = args.testset or loop.settings()["testset"]
            if not args.word.strip():
                raise SystemExit("Say which word, e.g.: uv run python -m voight_comp loop hide Chad --testset podcasts")
            changed = pipeline.hide_everywhere(loop.study_for(name), args.word)
            if changed:
                print(f"Hid '{args.word}' in {', '.join(changed)}. They stay approved, since the only change is that "
                      f"more is hidden. Run the round again.")
            else:
                print(f"'{args.word}' is already hidden everywhere it appears. Run the round again.")
        elif args.action == "round":
            r = loop.run_round(args.change, args.judge, None, args.testset)
            spec = r["spec"]
            print(f"Round {r['round']}: working {r['working'][spec].get('judge_average')}, "
                  f"held out {r['held_out'][spec].get('judge_average')} -> {r['decision']}. {r['why']}")
            print(f"Report: evals/rounds/{r['round']:02d}.md  Cost: ${r['cost_usd']:.4f}")
            if r["trust_flag"]:
                print("Judge trust:", r["trust_flag"])
        elif args.action == "status":
            for r in loop.scoreboard():
                spec = r["spec"]
                print(f"{r['round']:>3}  {r['decision']:<8} working {r['working'][spec].get('judge_average')}  "
                      f"held out {r['held_out'][spec].get('judge_average')}  {r['judge_name']}  {r['change']}")
        else:
            new = loop.collect_backlog()
            print(f"{len(new)} new item(s) in evals/backlog.md")
    elif args.cmd == "studies":
        with db.session() as conn:
            for r in db.rows(conn, "SELECT id, name, kind FROM studies WHERE kind != 'eval' ORDER BY id"):
                print(f"{r['id']:4d}  {r['name']}  ({r['kind']})")
    elif args.cmd == "add":
        from . import media, pipeline

        for item in args.items:
            if item.startswith(("http://", "https://")):
                tid = media.create_pending(args.study, item[:200], "link", source_url=item, source_kind="podcast")
                media.process(tid)
            else:
                path = Path(item).expanduser()
                kind = media.kind_for(path.name)
                if kind == "text":
                    tid = pipeline.add_file(args.study, path.name, path.read_bytes())
                elif kind == "unknown":
                    print(f"Skipped {path.name}: not a supported file type")
                    continue
                else:
                    import shutil

                    tid = media.create_pending(args.study, path.stem, kind, filename=path.name)
                    dest = media.media_dir(args.study) / f"{tid}-{media.safe_name(path.name)}"
                    shutil.copy(path, dest)
                    with db.session() as conn:
                        db.update(conn, "transcripts", tid, {"media_path": str(dest), "media_bytes": dest.stat().st_size})
                    media.process(tid)
            with db.session() as conn:
                t = db.row(conn, "SELECT title, media_status, media_error FROM transcripts WHERE id = ?", (tid,))
            print(f"{tid}: {t['title']} ({t['media_status']}{': ' + t['media_error'] if t['media_error'] else ''})")


def load_demo() -> int:
    from . import pipeline

    root = config.project_root() / "samples"
    spec = json.loads((root / "study.json").read_text())
    sid = pipeline.create_study(spec["name"], "interviews", spec.get("context", ""), spec.get("instructions", ""))
    with db.session() as conn:
        for g in spec.get("glossary", []):
            db.insert(conn, "glossary", {"study_id": sid, "term": g["term"], "meaning": g.get("meaning", ""),
                                         "also_called": g.get("also_called", ""),
                                         "not_to_be_confused_with": g.get("not_to_be_confused_with", ""),
                                         "created_at": db.now()})
    for path in sorted(root.glob("*.txt")):
        pipeline.add_file(sid, path.name, path.read_bytes())
    return sid


if __name__ == "__main__":
    main()
