from fastapi.testclient import TestClient

from voight_comp import media


def test_server_flow():
    from voight_comp.server import app

    c = TestClient(app)
    assert c.get("/").status_code == 200
    sid = c.post("/api/studies", json={"name": "S"}).json()["id"]
    r = c.post(f"/api/studies/{sid}/upload", files=[("files", ("a.txt", b"Jo Bell: The ATS form was so slow I gave up on it.", "text/plain")),
                                                     ("files", ("b.exe", b"x", "application/octet-stream"))])
    body = r.json()
    assert len(body["added"]) == 1 and body["errors"]
    tid = body["added"][0]
    t = c.get(f"/api/transcripts/{tid}").json()
    assert "Jo Bell" not in t["anon_text"]
    assert c.post(f"/api/studies/{sid}/summarize", json={"provider": "scripts"}).status_code == 400  # not approved yet
    c.post(f"/api/transcripts/{tid}/approve")
    job = c.post(f"/api/studies/{sid}/summarize", json={"provider": "scripts"}).json()["job"]
    import time
    for _ in range(50):
        if c.get(f"/api/jobs/{job}").json()["status"] != "running":
            break
        time.sleep(0.1)
    assert c.get(f"/api/jobs/{job}").json()["status"] == "done"
    assert c.get(f"/api/studies/{sid}/results").json()["highlights"]
    assert c.get("/api/status").json()["name_finder"] is True
    assert "# S" in c.get(f"/api/studies/{sid}/export.md").text


def test_html_to_text_and_paragraphs():
    title, text = media.html_to_text("<html><head><title>Ep 12</title><script>x()</script></head><body><nav>Home</nav>"
                                     "<p>Recruiters now read the first hundred applications and stop.</p></body></html>")
    assert title == "Ep 12" and "Recruiters" in text and "Home" not in text and "x()" not in text
    out = media.paragraphs([(0, "Hello."), (30, "Still here."), (65, "New minute.")])
    assert out.startswith("[00:00] Hello. Still here.") and "[01:05] New minute." in out


def test_kind_for():
    assert media.kind_for("memo.m4a") == "audio"
    assert media.kind_for("call.MOV") == "video"
    assert media.kind_for("board.HEIC") == "image"
    assert media.kind_for("notes.docx") == "text"
