"""Compare models, the blind judge, spot checks and the spend cap, with fake providers (nothing paid runs)."""
import json
import re

import pytest

from voight_comp import compare, config, db, pipeline, providers, prompts
from voight_comp.cli import load_demo


def _approved_ids():
    sid = load_demo()
    with db.session() as conn:
        ids = [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ?", (sid,))]
    for tid in ids:
        pipeline.approve(tid)
    return sid, ids


class FakeJudge:
    """Gives whichever output is labeled A a 5 on everything and the rest a 2, and remembers what it saw."""

    name = "anthropic"
    model = "claude-fable-5-2"
    seen = []

    def __init__(self, model=None):
        pass

    def complete(self, system, user, schema, max_tokens=16000):
        FakeJudge.seen.append(user)
        labels = re.findall(r"OUTPUT ([A-Z]) ", user)
        grades = []
        for lab in labels:
            score = 5 if lab == "A" else 2
            g = {"label": lab, "best": "b", "worst": "w"}
            for k in compare.JUDGE_KEYS:
                g[k] = score
                g[k + "_why"] = f"{k} for {lab}"
            grades.append(g)
        data = {"grades": grades}
        return providers.Result(data, json.dumps(data), 1000, 200)


def test_compare_runs_blind_judge_and_spot_check(monkeypatch):
    sid, ids = _approved_ids()
    real_get = providers.get

    def fake_get(provider, model=None):
        if provider == "anthropic":
            return FakeJudge(model)
        return real_get(provider, model)

    monkeypatch.setattr(providers, "get", fake_get)
    monkeypatch.setattr(providers, "check_spend_cap", lambda extra=0.0: None)
    FakeJudge.seen.clear()

    # Two copies of the no-model run, so the judge has two outputs to tell apart.
    specs = ["scripts", "scripts:again"]
    res = compare.run_compare(sid, ids, specs, "anthropic:claude-fable-5-2")
    assert res["kind"] == "model_compare" and not res["judge_error"], res["judge_error"]
    assert all(not r["error"] for r in res["rows"])

    # The judge saw labels, never model names.
    prompt = FakeJudge.seen[0]
    assert "OUTPUT A" in prompt and "OUTPUT B" in prompt
    for word in ("scripts", "Ollama", "Opus", "Qwen"):
        assert not re.search(rf"\b{word}\b", prompt)  # whole words: "transcripts" is fine

    # Grades went back to the right model: whichever spec got label A scored 5.
    labels = res["judge"]["labels"]
    for r in res["rows"]:
        expect = 5 if labels["A"] == r["spec"] else 2
        assert r["judge"]["average"] == expect
    # Real cost from tokens: 1000 in, 200 out at Fable's $8/$40 per million.
    assert res["judge"]["cost_usd"] == pytest.approx(config.cost_usd("claude-fable-5-2", 1000, 200))
    assert res["total_cost_usd"] == pytest.approx(res["judge"]["cost_usd"])

    # Code checks ran on every output.
    for r in res["rows"]:
        assert set(r["checks"]) >= {"quotes_word_for_word", "themes_with_2_quotes"}

    # Spot check, then the trust rate.
    spec = res["rows"][0]["spec"]
    compare.spot_check(res["file"], spec, "coverage", True)
    compare.spot_check(res["file"], spec, "specificity", False, "too vague")
    compare.spot_check(res["file"], spec, "coverage", True)  # same grade again replaces, doesn't add
    assert compare.judge_trust() == {"checked": 2, "agreed": 1, "rate": 0.5}


def test_unapproved_sources_never_reach_a_compare():
    sid = load_demo()
    with db.session() as conn:
        ids = [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ?", (sid,))]
    with pytest.raises(pipeline.NotApproved):
        compare.run_compare(sid, ids, ["scripts"], None)
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0] == 0


def test_spend_cap_stops_cloud_calls():
    config.save_app_settings({"spend_cap_usd": 1.0})
    with db.session() as conn:
        conn.execute("INSERT INTO llm_calls (step, provider, model, prompt_version, system_prompt, user_prompt, "
                     "cost_usd, created_at) VALUES ('x','anthropic','claude-opus-5-5','v','s','u', 0.9, ?)", (db.now(),))
    providers.check_spend_cap()  # 0.90 of 1.00 spent: still fine
    with pytest.raises(providers.SpendCapReached):
        providers.check_spend_cap(0.2)
    config.save_app_settings({"spend_cap_usd": 0})  # 0 turns the cap off
    providers.check_spend_cap(100)


def test_judge_schema_has_every_rubric_line():
    props = prompts.JUDGE_COMPARE_SCHEMA["properties"]["grades"]["items"]["properties"]
    for key, _, _ in prompts.RUBRIC:
        assert key in props and key + "_why" in props


def test_estimate_matches_a_real_fable_judge_run():
    """Dec 17 on Charlie's Mac: Fable judged 3 outputs of 1,533 characters for $0.0989."""
    est = compare.estimate_cost(1533, ["scripts", "ollama:qwen3:8b", "anthropic:claude-haiku-5-5"],
                                "anthropic:claude-fable-5-2")
    assert 0.0989 <= est <= 0.0989 * 1.5
    loop_round = sum(compare.estimate_cost(c, ["scripts"], "anthropic:claude-fable-5-2") for c in (4665, 2038))
    assert loop_round < 0.15


def test_langfuse_key_check_leaves_unusual_public_keys_to_langfuse(monkeypatch):
    """Dec 17: Charlie's public key doesn't start pk-lf-, so only Langfuse's own answer decides."""
    from voight_comp import tracing

    assert "swapped" in tracing._key_problem("sk-lf-abc", "pk-lf-abc")
    assert "quotes" in tracing._key_problem('"pk-lf-abc"', "sk-lf-abc")
    assert tracing._key_problem("cmxr11abc", "sk-lf-abc") == ""
    assert "abc" not in tracing._key_problem("sk-lf-abc", "pk-lf-abc")

    class Refused(Exception):
        status_code = 401

    class FakeLangfuse:
        def __init__(self, **kw):
            self.public = kw["public_key"]

        def auth_check(self):
            if self.public == "cmxr11abc":
                raise Refused("Unauthorized")
            return True

    import langfuse
    monkeypatch.setattr(langfuse, "Langfuse", FakeLangfuse)
    client, err = tracing.check_langfuse("cmxr11abc", "sk-lf-abc", "https://us.cloud.langfuse.com")
    assert client is None and "401" in err and "project ID" in err and "cmxr11abc" not in err
    client, err = tracing.check_langfuse("cmxr22ok", "sk-lf-abc", "https://us.cloud.langfuse.com")
    assert client is not None and err == ""
