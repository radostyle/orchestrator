import pytest

from orch.workspace import WorkspaceError, apply, is_file_in, materialize, seed


def test_materialize_writes_content(tmp_path):
    written = materialize(tmp_path, 7, [{"path": "shortener.py", "content": "print(1)\n"}])
    assert written == tmp_path / "7"
    assert (written / "shortener.py").read_text() == "print(1)\n"


def test_materialize_rejects_parent_and_absolute_paths(tmp_path):
    before = list(tmp_path.iterdir())
    with pytest.raises(WorkspaceError):
        materialize(tmp_path, 1, [{"path": "../secret.txt", "content": "no"}])
    with pytest.raises(WorkspaceError):
        materialize(tmp_path, 1, [{"path": "/tmp/secret.txt", "content": "no"}])
    assert list(tmp_path.iterdir()) == before


def test_seed_copies_the_base_and_skips_build_output(tmp_path):
    base = tmp_path / "base"
    (base / "src").mkdir(parents=True)
    (base / "src" / "App.java").write_text("class App {}\n")
    (base / "target").mkdir()
    (base / "target" / "App.class").write_text("no")
    written = seed(tmp_path / "ws", 1, base)
    assert (written / "src" / "App.java").read_text() == "class App {}\n"
    assert not (written / "target").exists()


def test_overlay_keeps_unmentioned_files_and_deletes(tmp_path):
    materialize(tmp_path, 3, [{"path": "keep.py", "content": "a"}, {"path": "old.py", "content": "old"}])
    materialize(
        tmp_path,
        3,
        [{"path": "old.py", "deleted": True}, {"path": "keep.py", "content": "b"}],
        overlay=True,
    )
    dest = tmp_path / "3"
    assert not (dest / "old.py").exists()
    assert (dest / "keep.py").read_text() == "b"


def test_is_file_in_accepts_a_path_object(tmp_path):
    (tmp_path / "app.py").write_text("x")
    assert is_file_in(tmp_path, {"path": "app.py"})
    assert not is_file_in(tmp_path, {"path": "missing.py"})
    assert not is_file_in(tmp_path, 3)


def test_apply_writes_the_change_back_and_rejects_escape(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "keep.py").write_text("a")
    (base / "old.py").write_text("old")
    apply(base, [{"path": "old.py", "deleted": True}, {"path": "app.py", "content": "new\n"}])
    assert (base / "keep.py").read_text() == "a"
    assert not (base / "old.py").exists()
    assert (base / "app.py").read_text() == "new\n"
    with pytest.raises(WorkspaceError):
        apply(base, [{"path": "../secret.txt", "content": "no"}])


def test_materialize_replaces_the_previous_diff(tmp_path):
    materialize(tmp_path, 3, [{"path": "old.py", "content": "old"}, {"path": "keep.py", "content": "a"}])
    materialize(tmp_path, 3, [{"path": "keep.py", "content": "b"}])
    dest = tmp_path / "3"
    assert not (dest / "old.py").exists()
    assert (dest / "keep.py").read_text() == "b"
