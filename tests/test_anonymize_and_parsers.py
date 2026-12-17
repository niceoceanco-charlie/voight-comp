from voight_comp import anonymize as anon
from voight_comp import parsers


def test_names_share_one_token_and_keep_list_wins():
    text = ("Maria Lopez: I run ops at Acme Health in Pittsburgh. My manager Dave Chen set up Salesforce. "
            "maria hates the SKU sheet. Talk to Dave.")
    out, rows = anon.anonymize(text, keep=["SKU sheet", "Salesforce"])
    assert "Maria" not in out and "maria" not in out and "Dave" not in out
    assert "Salesforce" in out and "SKU sheet" in out
    assert out.count("[PERSON_2]") == 2  # Dave Chen and Dave
    assert {r["label"] for r in rows} >= {"PERSON", "COMPANY", "PLACE"}


def test_regex_details():
    out, _ = anon.anonymize("Call (412) 555-0199, email a.b@c.example, SSN 123-45-6789, 1200 Market Street.")
    for secret in ("555-0199", "a.b@c.example", "123-45-6789", "1200 Market Street"):
        assert secret not in out


def test_leak_check_finds_hidden_words():
    _, rows = anon.anonymize("Priya Shah: hello")
    assert anon.leak_check("please summarize what Priya Shah said", rows)
    assert not anon.leak_check("please summarize what [PERSON_1] said", rows)


def test_vtt_and_srt():
    vtt = b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v Ana Ruiz>Hello there\n\n00:00:03.000 --> 00:00:05.000\n<v Ana Ruiz>Second line\n"
    text = parsers.parse("call.vtt", vtt)
    assert "-->" not in text and "Ana Ruiz: Hello there" in text
    srt = b"1\n00:00:01,000 --> 00:00:02,000\nHi\n\n2\n00:00:02,000 --> 00:00:03,000\nBye\n"
    assert "-->" not in parsers.parse("x.srt", srt)
