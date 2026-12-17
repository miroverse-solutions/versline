from pathlib import Path
from types import SimpleNamespace

import pytest

from versline.services import transcription


@pytest.mark.parametrize("filename", ["سمینار .mp3", "سمینار..mp3", " .mp3"])
def test_windows_cache_for_stem_with_trailing_space_or_dot(tmp_path, monkeypatch, filename):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(transcription, "os", SimpleNamespace(name="nt"))
    source = tmp_path / filename
    source.touch()

    clean_cache = Path("work_dir") / "سمینار"
    clean_cache.mkdir(parents=True)
    legacy_progress = clean_cache / "progress.json"
    legacy_progress.write_text("legacy", encoding="utf-8")

    cache = transcription._work_dir_for(str(source))
    assert cache.name == cache.name.rstrip(" .")
    assert cache != clean_cache
    assert (cache / "source.txt").read_text(encoding="utf-8") == str(source.resolve())
    (cache / "temp_chunks").mkdir()
    assert transcription._work_dir_for(str(source)) == cache

    assert transcription._work_dir_for(str(tmp_path / "سمینار.mp3")) == clean_cache
    assert legacy_progress.read_text(encoding="utf-8") == "legacy"
