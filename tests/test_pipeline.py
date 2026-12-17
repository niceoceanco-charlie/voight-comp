import pytest

from voight_comp import db, evals, pipeline
from voight_comp.cli import load_demo


def _ids(sid):
    with db.session() as conn:
        return [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ?", (sid,))]


def test_unapproved_transcripts_never_reach_a_model():
    sid = load_demo()
    with pytest.raises(pipeline.NotApproved):
        pipeline.summarize(_ids(sid)[0], "scripts")
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0] == 0


def test_demo_end_to_end_with_scripts_and_improvement_loop():
    sid = load_demo()
    for tid in _ids(sid):
        pipeline.approve(tid)
        pipeline.summarize(tid, "scripts")
    run_id = pipeline.synthesize(sid, "scripts")
    with db.session() as conn:
        calls = db.rows(conn, "SELECT * FROM llm_calls")
        run = db.row(conn, "SELECT * FROM runs WHERE id = ?", (run_id,))
        raw = " ".join(r["raw_text"] for r in db.rows(conn, "SELECT raw_text FROM transcripts"))
        insight = db.rows(conn, "SELECT * FROM insights WHERE study_id = ?", (sid,))[0]
        hl = db.rows(conn, "SELECT * FROM highlights WHERE study_id = ?", (sid,))
    # Nothing sent to the scripts baseline contains a hidden name or email.
    for c in calls:
        for secret in ("Dana Whitfield", "Luis Ortega", "Renee Park", "luis.ortega.data@example.com", "610-555-0142"):
            assert secret in raw
            assert secret not in c["system_prompt"] + c["user_prompt"]
    assert run["status"] == "done"
    assert db.unj(run["scores_json"])["citation_validity"] == 1.0
    assert all(h["grounding"] == 1.0 for h in hl)  # scripts quotes come straight from the text

    # Corrections: lesson, lesson, test (every third is held out).
    splits = [pipeline.add_correction("insight", insight["id"], f"Fix {n}", "wrong framing") for n in range(3)]
    with db.session() as conn:
        assert [r["split"] for r in db.rows(conn, "SELECT split FROM corrections ORDER BY id")] == ["lesson", "lesson", "test"]
        study, glossary, lessons = pipeline.study_settings(conn, sid)
    assert len(lessons) == 2 and len(splits) == 3

    result = evals.eval_corrections(sid, "scripts", split="test")
    assert result["scores"]["correction_fix_rate"] in (0.0, 1.0)
    assert result["settings"]["lessons"] == 2


def test_synthesis_and_anonymize_evals_run():
    r = evals.eval_synthesis("scripts")
    assert r["scores"]["citation_validity"] == 1.0
    assert "expected_theme_recall" in r["scores"]
    a = evals.eval_anonymize()
    assert a["scores"]["hide_recall"] > 0.8
    assert len(evals.list_results()) == 2
