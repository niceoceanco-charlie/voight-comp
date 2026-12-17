import pytest


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VOIGHT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    from voight_comp import db, tracing

    tracing.set_langfuse_client(None)
    db.init()
    yield tmp_path / "data"
