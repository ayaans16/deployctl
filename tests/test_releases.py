import subprocess
from datetime import datetime, timezone

from app import releases

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def git(*args):
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], check=True, capture_output=True)


def test_release_id_uses_the_git_sha_and_marks_uncommitted_changes(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    git("init")
    (tmp_path / "app.py").write_text("one")
    git("add", "app.py")
    git("commit", "-m", "first")

    clean = releases.new_release_id(NOW)
    (tmp_path / "app.py").write_text("two")
    dirty = releases.new_release_id(NOW)

    assert clean.startswith("20260102-030405-")
    assert dirty == f"{clean}-dirty"
    assert releases.RELEASE_ID.fullmatch(clean) and releases.RELEASE_ID.fullmatch(dirty)


def test_release_id_without_git(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    assert releases.new_release_id(NOW) == "20260102-030405-nogit"
