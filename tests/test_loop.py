"""The improvement loop and the stand-in judge. No model calls."""
from voight_comp import loop, standin_judge

TRANSCRIPTS = [
    {"label": "T1", "text": "The ATS rejected me after a knockout question about relocation. I hate the knockout questions."},
    {"label": "T2", "text": "The recruiter was ghosting me for weeks. Ghosting after a final round is the worst."},
]
GLOSSARY = [{"term": "knockout question", "also_called": "screening question"},
            {"term": "ghosting", "also_called": ""}]


def good_output():
    return {
        "label": "A",
        "themes": [
            {"name": "Knockout questions reject people", "description": "",
             "quotes": ["after a knockout question about relocation", "I hate the knockout questions"]},
            {"name": "Recruiters ghosting candidates", "description": "",
             "quotes": ["The recruiter was ghosting me for weeks", "Ghosting after a final round is the worst"]},
        ],
        "insights": [{"statement": "Candidates resent the knockout question on relocation",
                      "quotes": ["after a knockout question about relocation"]}],
        "opportunities": ["How might we tell candidates why a knockout question rejected them?",
                          "How might we stop ghosting after a final round?"],
    }


def bad_output():
    return {
        "label": "B",
        "themes": [{"name": "i'm / like / told", "description": "", "quotes": ["I hate the knockout questions"]}],
        "insights": [{"statement": "2 quotes from 1 source", "quotes": ["I hate the knockout questions"]}],
        "opportunities": ["How might we address i'm?"],
    }


def test_standin_rewards_specific_output():
    good = standin_judge.grade_output(good_output(), TRANSCRIPTS, GLOSSARY)
    bad = standin_judge.grade_output(bad_output(), TRANSCRIPTS, GLOSSARY)
    assert good["specificity"][0] == 5 and good["glossary_use"][0] == 5 and good["coverage"][0] == 5
    assert bad["specificity"][0] < 3
    for pattern in ("[theme name is a word list]", "[template insight]", "[vague opportunity]"):
        assert pattern in bad["specificity"][1]
    assert "[theme with fewer than 2 quotes]" in bad["theme_support"][1]
    assert "[transcript not covered] T2" in bad["coverage"][1]


def test_standin_grade_shape_matches_model_judge():
    out = standin_judge.grade([good_output(), bad_output()], TRANSCRIPTS, GLOSSARY)
    row = out["grades"][1]
    for k in standin_judge.KEYS:
        assert 1 <= row[k] <= 5 and isinstance(row[k + "_why"], str)
    assert row["worst"] in standin_judge.KEYS


def _row(score, why):
    return {"name": "No model", "judge": {"scores": {"specificity": score}, "why": {"specificity": why}}}


def test_failure_patterns_split_multi_pattern_reasons():
    res = [{"rows": [_row(2, "[theme name is a word list] 3 of 6. [template insight] 6 of 6."),
                     _row(5, "[vague opportunity] should be ignored, grade is high"),
                     _row(1, "A model judge's own words")]}]
    pats = {p["pattern"]: p for p in loop.failure_patterns(res)}
    assert set(pats) == {"theme name is a word list", "template insight", "low specificity"}
    assert pats["template insight"]["examples"][0]["why"] == "6 of 6."


def _entry(n, w, h, decision="keep", fp="abc"):
    return {"round": n, "judge_fingerprint": fp, "decision": decision,
            "working": {"scripts": {"judge_average": w}}, "held_out": {"scripts": {"judge_average": h}}}


def test_decide_keep_revert_baseline():
    assert loop.decide(_entry(1, 3, 3), [], "scripts", 0)[0] == "baseline"
    board = [_entry(1, 3.0, 3.0, "baseline"), _entry(2, 2.5, 2.5, "revert")]
    # compares with the last kept or baseline round, not the reverted one
    assert loop.decide(_entry(3, 3.2, 3.0), board, "scripts", 0)[0] == "keep"
    assert loop.decide(_entry(3, 3.0, 3.5), board, "scripts", 0)[0] == "revert"
    verdict, why = loop.decide(_entry(3, 3.5, 2.8), board, "scripts", 0)
    assert verdict == "revert" and "Held-out dropped" in why
    assert loop.decide(_entry(3, 3.5, 2.9), board, "scripts", 0.1)[0] == "keep"


def test_decide_only_compares_rounds_from_the_same_judge():
    board = [_entry(1, 4.0, 4.0, "baseline", fp="fable")]
    assert loop.decide(_entry(2, 2.0, 2.0, fp="standin"), board, "scripts", 0)[0] == "baseline"


def test_fingerprint_changes_with_judge():
    assert loop.judge_fingerprint("standin") != loop.judge_fingerprint("anthropic:claude-fable-5-2")
    assert loop.judge_fingerprint("standin") == loop.judge_fingerprint("standin")


def test_standin_v2_catches_glued_theme_names():
    out = good_output()
    out["themes"][0]["name"] = "Hate knockout and questions"
    g = standin_judge.grade_output(out, TRANSCRIPTS, GLOSSARY)
    assert "[theme name not a phrase from its quotes]" in g["specificity"][1]
    assert "not a phrase" not in standin_judge.grade_output(good_output(), TRANSCRIPTS, GLOSSARY)["specificity"][1]


def test_scripts_themes_follow_glossary_topics_and_skip_contact_lines():
    from voight_comp import scripts

    user = "HIGHLIGHTS\n" + "\n".join([
        'H1 [T1] (x) P1: "The knockout questions rejected me in eleven minutes and I hate it."',
        'H2 [T2] (x) P2: "Another knockout question asked about relocation, which felt unfair."',
        'H3 [T1] (x) P1: "I got ghosted after the final round, which was awful."',
        'H4 [T2] (x) P2: "They ghosted me for three weeks."',
        'H5 [T1] (x) P1: "You can reach me at [PHONE_1] if you want to follow up."',
    ])
    gl = [{"term": "knockout question", "aliases": []}, {"term": "ghosting", "aliases": []}]
    out = scripts.synthesize(user, gl)
    names = [t["name"] for t in out["themes"]]
    assert names[:2] == ["Knockout question", "Ghosting"] or set(names[:2]) == {"Knockout question", "Ghosting"}
    assert all("H5" not in t["highlight_ids"] for t in out["themes"])
    assert all("address" not in o["how_might_we"] for o in out["opportunities"])
def test_podcast_fetch_keeps_the_stretch_and_skips_a_chapter_list():
    from voight_comp import podcast_fetch

    chapters = "".join(f"<li>{m}:00 Chapter {m}</li>" for m in range(0, 30, 3))
    turns = "".join(f"<p>Speaker {1 + m % 2} {m}:{s:02d}</p><p>Line said at minute {m} second {s}, with words.</p>"
                    for m in range(0, 30) for s in (0, 30))
    page = f"<html><body><ul>{chapters}</ul><div>Copy Transcript</div>{turns}<h2>Follow</h2></body></html>"
    text, how = podcast_fetch.trim(podcast_fetch.page_lines(page),
                                   {"start": "5:00", "end": "7:00", "starts_after": "Copy Transcript"})
    assert "minute 5 second 0" in text and "minute 6 second 30" in text
    assert "minute 4 " not in text and "minute 7 " not in text and "Chapter" not in text
    assert text.splitlines()[0].startswith("Speaker 2: Line said at minute 5")  # label joined, time gone
    assert "timestamps" in how

    plain = "<p>Transcript</p>" + "".join(f"<p>WONG: Paragraph {i} of the show, said out loud.</p>" for i in range(100))
    text, how = podcast_fetch.trim(podcast_fetch.page_lines(plain + "<p>Copyright NPR</p>"),
                                   {"start": "5:00", "end": "10:00", "length": "20:00", "starts_after": "Transcript",
                                    "ends_before": "Copyright"})
    assert "Paragraph 25 " in text and "Paragraph 49 " in text and "Paragraph 10 " not in text
    assert "Paragraph 60 " not in text and "position" in how


def test_rounds_compare_only_within_one_test_set():
    from voight_comp import loop

    board = [{"round": 8, "judge_fingerprint": "f", "decision": "keep", "testset": "fictional",
              "working": {"scripts": {"judge_average": 2.4}}, "held_out": {"scripts": {"judge_average": 2.6}}}]
    new = {"judge_fingerprint": "f", "testset": "podcasts", "working": {"scripts": {"judge_average": 1.0}},
           "held_out": {"scripts": {"judge_average": 1.0}}}
    assert loop.decide(new, board, "scripts", 0)[0] == "baseline"


def test_podcast_fetch_reads_times_on_the_same_line_as_the_words_and_ignores_a_stray_time():
    """Dec 17: 'Demystifying the ATS' came out at 2,437 characters for 1:22 to 11:47. Turns whose label and words
    share a line, or a time that goes backwards, must not cut the stretch short."""
    from voight_comp import podcast_fetch

    words = "We talked about how recruiters read resumes and what the applicant tracking system does. " * 5
    turns = []
    for m in range(0, 20):
        turns.append(f"<p>Speaker {1 + m % 2} {m}:05 {words}</p>")
        if m == 4:
            turns.append("<p>0:42</p>")  # a stray time that goes backwards
    page = ("<ul>" + "".join(f"<li>{m}:00 Chapter</li>" for m in (0, 6, 12)) + "</ul><div>Copy Transcript Copied</div>"
            + "".join(turns))
    text, how = podcast_fetch.trim(podcast_fetch.page_lines(page),
                                   {"start": "1:00", "end": "11:00", "length": "20:00", "starts_after": "Copy Transcript"})
    assert "timestamps" in how and len(text) > 10 * len(words) * 0.9
    assert text.count("Speaker") == 10 and "Chapter" not in text


def test_podcast_fetch_falls_back_to_position_when_times_give_too_little():
    from voight_comp import podcast_fetch

    stamps = "".join(f"<p>{m}:00</p>" for m in range(0, 12))  # times with no words between them
    body = "".join(f"<p>Host: Paragraph {i} of the show, said out loud by the host.</p>" for i in range(200))
    text, how = podcast_fetch.trim(podcast_fetch.page_lines(stamps + body),
                                   {"start": "2:00", "end": "10:00", "length": "20:00"})
    assert "position" in how and "too little" in how and "Paragraph 100 " in text


def test_podcast_fetch_keeps_every_fragment_in_its_turn():
    """Dec 17: the ATS page splits each turn into phrases and lone commas. They came out as "right: ," and
    "Exactly: ...", which the privacy check then took for speakers named Exactly, Well and Really."""
    from voight_comp import podcast_fetch

    page = ("<div>Copy Transcript Copied</div>"
            "<div>Speaker 1 0:00</div><div>Welcome to the</div><div>podcast</div><div>,</div>"
            "<div>your military transition debrief</div><div>.</div>"
            "<div>Speaker 2 1:21</div><div>Nothing will get done</div>"
            "<div>Speaker 2 1:22</div><div>Exactly</div><div>.</div>"
            "<div>Speaker 1 1:24</div><div>Well</div><div>,</div><div>okay</div><div>, so let's get into it. Really.</div>"
            + "".join(f"<div>Speaker 2 {m}:00</div><div>Like</div><div>, the applicant tracking system is just "
                      f"that, it helps recruiters track applicants.</div>" for m in range(2, 14)))
    text, how = podcast_fetch.trim(podcast_fetch.page_lines(page), {"start": "0:00", "end": "12:00", "length": "20:00",
                                                                    "starts_after": "Copy Transcript"})
    lines = text.splitlines()
    assert lines[0] == "Speaker 1: Welcome to the podcast, your military transition debrief."
    assert "Speaker 2: Exactly." in lines and "Speaker 1: Well, okay, so let's get into it. Really." in lines
    assert all(line.startswith("Speaker ") for line in lines)

    from voight_comp import anonymize

    hidden = {e.original for e in anonymize.detect(text)}
    assert not hidden & {"Exactly", "Well", "Really", "Like", "Source"}


def test_common_words_before_a_colon_are_not_speakers_but_names_still_are():
    from voight_comp import anonymize

    hidden = {e.original for e in anonymize.detect("Exactly: that's it.\nSource: the show\nWill: I agree.\n"
                                                   "Norris: welcome back.\n")}
    assert "Will" in hidden and "Norris" in hidden
    assert "Exactly" not in hidden and "Source" not in hidden


def test_ordinary_words_are_not_people_and_the_guard_says_untick(tmp_path, monkeypatch):
    from voight_comp import anonymize as anon
    assert anon.looks_common("It\u2019s") and anon.looks_common("Quite") and anon.looks_common("Don\u2019t")
    assert not anon.looks_common("Dana\u2019s") and not anon.looks_common("Will") and not anon.looks_common("Norris")
    found = {e.original for e in anon.detect("Quite: yes.\nHost: It\u2019s true, Quite. Dana Reyes said so.\n")}
    assert "Quite" not in found and "It\u2019s" not in found and "Dana Reyes" in found

    monkeypatch.setenv("VOIGHT_DATA_DIR", str(tmp_path))
    from voight_comp import db, pipeline
    db.init()
    sid = pipeline.create_study("guard words", "interviews", "", "")
    a = pipeline.add_file(sid, "02.txt", b"Host: Dana Reyes reviews every resume.\n")
    b = pipeline.add_file(sid, "03.txt", b"Host: Quite a lot of people apply.\n")
    with db.session() as c:  # an older run hid "Quite" in 02, as the name finder used to
        c.execute("INSERT INTO redactions (transcript_id, original, label, token, detector, count, enabled) "
                  "VALUES (?, 'Quite', 'PERSON', '[PERSON_9]', 'ner', 1, 1)", (a,))
    for t in (a, b):
        pipeline.apply_redactions(t); pipeline.approve(t)
    with db.session() as c:
        texts = [db.row(c, "SELECT anon_text FROM transcripts WHERE id=?", (t,))["anon_text"] for t in (a, b)]
        try:
            pipeline.guard(c, [a, b], "system\n" + "\n".join(texts))
            raise AssertionError("guard should stop")
        except pipeline.NotApproved as e:
            msg = str(e)
    assert "ordinary word" in msg and "Open '02'" in msg and "Never hide it" in msg and "Hide it everywhere" not in msg


def test_a_name_run_into_an_ordinary_word_keeps_only_the_name():
    from voight_comp import anonymize as anon
    ents = {e.original: e for e in anon.detect("Host: Thanks, Matt Alder Quite. Tracy Stdic It\u2019s good to talk.\n")}
    assert all("Quite" not in o and "It\u2019s" not in o for o in ents)
    assert all("Quite" not in e.aliases and "It\u2019s" not in e.aliases for e in ents.values())


def test_guard_lists_every_source_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("VOIGHT_DATA_DIR", str(tmp_path))
    from voight_comp import db, pipeline
    db.init()
    sid = pipeline.create_study("guard all", "interviews", "", "")
    a = pipeline.add_file(sid, "02.txt", b"Host: Dana Reyes reviews every resume.\n")
    b = pipeline.add_file(sid, "04.txt", b"Host: Chad Sowash said it first.\n")
    for t in (a, b):
        pipeline.apply_redactions(t); pipeline.approve(t)
    with db.session() as c:
        try:
            pipeline.guard(c, [a, b], "system\nDana Reyes and Chad Sowash")
            raise AssertionError("guard should stop")
        except pipeline.NotApproved as e:
            msg = str(e)
    assert "'02'" in msg and "'04'" in msg and "Dana Reyes" in msg and "Chad Sowash" in msg


def test_hide_everywhere_keeps_approval_and_clears_the_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("VOIGHT_DATA_DIR", str(tmp_path))
    from voight_comp import db, pipeline
    db.init()
    sid = pipeline.create_study("hide all", "interviews", "", "")
    a = pipeline.add_file(sid, "04.txt", b"Host: Chad Sowash here.\n")
    b = pipeline.add_file(sid, "05.txt", b"Host: Chad said it, and chad agreed. Chad's point stands.\n")
    with db.session() as c:  # as on his Mac: 05 had Chad unticked
        c.execute("UPDATE redactions SET enabled = 0 WHERE transcript_id = ?", (b,))
    for t in (a, b):
        pipeline.apply_redactions(t); pipeline.approve(t)
    changed = pipeline.hide_everywhere(sid, "Chad")
    assert "05" in changed
    with db.session() as c:
        texts = [db.row(c, "SELECT anon_text, anon_status FROM transcripts WHERE id=?", (t,)) for t in (a, b)]
        assert all(t["anon_status"] == "approved" for t in texts)
        assert all("chad" not in t["anon_text"].lower() for t in texts)
        pipeline.guard(c, [a, b], "system\n" + "\n".join(t["anon_text"] for t in texts))


def test_rounds_compare_only_on_the_same_transcripts():
    board = [dict(_entry(10, 1.8, 1.8, decision="baseline"), testset="p", n_working=4, n_held_out=3)]
    new = dict(_entry(12, 1.8, 1.8), testset="p", n_working=5, n_held_out=3)
    assert loop.decide(new, board, "scripts", 0)[0] == "baseline"
    board.append(dict(new, decision="baseline", working_ids=[1, 2, 3, 4, 5], held_out_ids=[6, 7, 8]))
    better = dict(_entry(13, 2.4, 1.9), testset="p", n_working=5, n_held_out=3, working_ids=[1, 2, 3, 4, 5],
                  held_out_ids=[6, 7, 8])
    assert loop.decide(better, board, "scripts", 0)[0] == "keep"


def test_scripts_skip_header_lines_and_questions():
    from voight_comp import scripts

    text = ('[Hiring Show, "Why nobody calls you back", 2026-01-05, from https://example.com/ep1]\n'
            "Host: What happened after you applied to all those places?\n"
            "Guest: I sent two hundred applications and heard back from four of them in total.\n"
            "Guest: The recruiter never told me the role had already been filled internally.\n")
    out = scripts.transcript("TRANSCRIPT:\n" + text, [])
    said = " ".join(h["quote"] for h in out["highlights"]) + out["summary"]
    assert "Why nobody calls" not in said and "example.com" not in said and "?" not in said
    assert "two hundred applications" in said


def test_scripts_name_themes_by_a_phrase_people_said_and_drop_fragment_groups():
    from voight_comp import scripts

    user = "TRANSCRIPT SUMMARIES\n- T1: a\n- T2: b\n- T3: c\n\nHIGHLIGHTS\n" + "\n".join([
        'H1 [T1] (x) P1: "Half the postings were ghost jobs that nobody planned to fill, which made me furious."',
        'H2 [T2] (x) P2: "I am sure ghost jobs are real because the same posting stayed up for a year."',
        'H3 [T3] (x) P3: "Recruiters told me ghost jobs keep the pipeline warm, and I hated hearing it."',
        'H4 [T1] (x) P1: "Half the postings were ghost jobs that nobody planned to fill, which made me furious."',
        'H5 [T2] (x) P2: "So at the end of the day, I mean, it is what it is."',
        'H6 [T3] (x) P3: "And I think it comes from a lot of things, honestly, I mean."',
        'H7 [T1] (x) P1: "[Hiring Show, \\"Ghost jobs\\", 2026-01-05, from https://example.com/ep1]"',
    ])
    out = scripts.synthesize(user, [])
    names = [t["name"] for t in out["themes"]]
    assert names and names[0] == "Ghost jobs"
    assert not any(n.startswith(("So at", "And I")) for n in names)
    ids = [i for t in out["themes"] for i in t["highlight_ids"]]
    assert "H4" not in ids and "H7" not in ids  # the duplicate and the title line
    assert "In 3 of 3 transcripts" in out["themes"][0]["description"]
    ins = out["insights"][0]["statement"]
    assert ins.startswith("People describe ghost jobs as a problem") and "comes up in" not in ins
