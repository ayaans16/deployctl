import json
import subprocess
from datetime import datetime, timezone
from unittest.mock import MagicMock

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


class FakeSFTP:
    """just enough of paramiko's SFTPClient, backed by a local directory as $HOME"""

    def __init__(self, home):
        self.home = str(home)

    def normalize(self, path):
        return self.home

    def open(self, path, mode):
        return open(path, {"r": "rb", "a": "a"}[mode])

    def close(self):
        pass


def fake_client(home):
    client = MagicMock()
    client.open_sftp.side_effect = lambda: FakeSFTP(home)
    return client


def test_record_appends_next_to_the_project_directory(tmp_path):
    (tmp_path / "apps").mkdir()
    client = fake_client(tmp_path)

    assert releases.record(client, "~/apps/", "myapp", "run", "r1")
    assert releases.record(client, "~/apps/", "myapp", "rollback", "r0")

    lines = (tmp_path / "apps" / "myapp.releases.jsonl").read_text().splitlines()
    assert [(json.loads(x)["action"], json.loads(x)["release"]) for x in lines] == [("run", "r1"), ("rollback", "r0")]


def test_record_failure_only_warns(tmp_path, capsys):
    assert releases.record(fake_client(tmp_path), "~/missing/", "myapp", "run", "r1") is False
    assert "Warning" in capsys.readouterr().out


def test_release_of_picks_the_newest_release_tag(monkeypatch):
    tags = ["myapp:previous", "myapp:20260101-000000-aaaa111", "myapp:20260102-000000-bbbb222"]
    monkeypatch.setattr(releases, "read_remote", lambda client, cmd: json.dumps(tags))

    assert releases.release_of(None, "myapp:previous") == "20260102-000000-bbbb222"


def test_release_of_untagged_image(monkeypatch):
    monkeypatch.setattr(releases, "read_remote", lambda client, cmd: None)

    assert releases.release_of(None, "myapp:previous") is None


def test_history_round_trip_is_newest_first_and_marks_the_current_release(tmp_path):
    client = fake_client(tmp_path)
    releases.record(client, "~", "myapp", "run", "r1")
    releases.record(client, "~", "myapp", "run", "r2")
    releases.record(client, "~", "myapp", "rollback", "r1")
    (tmp_path / "myapp.releases.jsonl").open("a").write("not json\n")

    lines = releases.format_history(releases.read(client, "~", "myapp")).splitlines()[1:]

    assert [line.split()[-2:] for line in lines] == [["rollback", "r1"], ["run", "r2"], ["run", "r1"]]
    assert lines[0].startswith("*") and not lines[1].startswith("*")


def test_history_is_empty_before_the_first_release(tmp_path):
    assert releases.read(fake_client(tmp_path), "~", "myapp") == []


def test_history_shows_the_deploy_result_on_its_run():
    entries = [
        {"action": "run", "release": "r1", "at": "2026-01-02T03:04:05+00:00"},
        {"action": "deploy", "release": "r1", "result": "failed at health_check"},
    ]

    lines = releases.format_history(entries).splitlines()

    assert len(lines) == 2
    assert lines[1].startswith("* 2026-01-02 03:04") and lines[1].endswith("failed at health_check")


def test_release_tags_ignores_other_tags_and_sorts_newest_first(monkeypatch):
    output = "latest\n20260101-000000-aaaa111\nprevious\n20260102-000000-bbbb222-dirty"
    monkeypatch.setattr(releases, "read_remote", lambda client, cmd: output)

    assert releases.release_tags(None, "myapp") == ["20260102-000000-bbbb222-dirty", "20260101-000000-aaaa111"]


def test_find_release_matches_ids_and_shas():
    available = ["20260103-000000-cccc333-dirty", "20260102-000000-bbbb222", "20260101-000000-bbbb222"]

    assert releases.find_release(available, "20260101-000000-bbbb222") == "20260101-000000-bbbb222"
    assert releases.find_release(available, "bbbb222") == "20260102-000000-bbbb222"  # newest wins
    assert releases.find_release(available, "cccc") == "20260103-000000-cccc333-dirty"
    assert releases.find_release(available, "bbbb222f0e1d2c3") == "20260102-000000-bbbb222"  # full sha
    assert releases.find_release(available, "bbb") is None  # too short to be safe
    assert releases.find_release(available, "dddd444") is None
