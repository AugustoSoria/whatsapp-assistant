import os
import stat

import pytest

from app.config import get_settings
from app.knowledge import embeddings


@pytest.fixture
def models_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MODELS_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def test_a_model_file_that_is_there_is_read_without_the_hub(models_dir, monkeypatch):
    folder = get_settings().embedding_dir
    folder.mkdir(parents=True)
    (folder / "tokenizer.json").write_text("{}")
    # Read-only, as in the image: anything that tries to write there fails.
    os.chmod(folder, stat.S_IREAD | stat.S_IEXEC)
    monkeypatch.setattr(embeddings, "hf_hub_download", lambda *a, **k: pytest.fail("called the Hub"))
    try:
        assert embeddings.model_file("tokenizer.json") == folder / "tokenizer.json"
    finally:
        os.chmod(folder, stat.S_IRWXU)


def test_a_missing_model_file_is_downloaded_for_the_pinned_revision(models_dir, monkeypatch):
    calls = []

    def fake_download(repo, filename, **kwargs):
        calls.append((repo, filename, kwargs))
        return str(kwargs["local_dir"] / filename)

    monkeypatch.setattr(embeddings, "hf_hub_download", fake_download)
    settings = get_settings()
    assert embeddings.model_file("tokenizer.json") == settings.embedding_dir / "tokenizer.json"
    assert calls == [(settings.embedding_repo, "tokenizer.json",
                      {"revision": settings.embedding_revision, "local_dir": settings.embedding_dir})]


def test_each_revision_has_its_own_folder(models_dir, monkeypatch):
    first = get_settings().embedding_dir
    monkeypatch.setenv("EMBEDDING_REVISION", "0123456789abcdef")
    get_settings.cache_clear()
    assert get_settings().embedding_dir != first
    assert get_settings().embedding_dir.parent == models_dir
