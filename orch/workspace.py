import shutil
from pathlib import Path


class WorkspaceError(Exception):
    pass


SKIP = {"target", "node_modules", ".git", ".venv", "__pycache__"}


def seed(root, run_id, base) -> Path:
    if base is None or (isinstance(base, str) and not str(base).strip()):
        raise WorkspaceError("base is missing")
    src = Path(base).expanduser()
    if not src.is_dir():
        raise WorkspaceError("base is missing")
    dest = Path(root) / str(run_id)
    if dest.exists():
        raise WorkspaceError("workspace already exists")
    copied = 0
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in SKIP for part in rel.parts) or not path.is_file():
            continue
        target = _safe(dest, rel.as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    if not copied:
        raise WorkspaceError("base is empty")
    return dest


def materialize(root, run_id, files, overlay=False) -> Path:
    dest = Path(root) / str(run_id)
    planned = _plan(dest, files)
    if overlay:
        dest.mkdir(parents=True, exist_ok=True)
    else:
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
    for path, content, deleted in planned:
        if deleted:
            if path.is_file():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return dest


def apply(base, files) -> Path:
    if base is None or (isinstance(base, str) and not str(base).strip()):
        raise WorkspaceError("base is missing")
    dest = Path(base).expanduser()
    if not dest.is_dir():
        raise WorkspaceError("base is missing")
    for path, content, deleted in _plan(dest, files):
        if deleted:
            if path.is_file():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return dest


def is_file_in(dest, raw) -> bool:
    path = raw.get("path") if isinstance(raw, dict) else raw
    if not isinstance(path, str):
        return False
    try:
        return _safe(Path(dest), path).is_file()
    except WorkspaceError:
        return False


def _plan(dest, files):
    if not isinstance(files, list) or not files:
        raise WorkspaceError("missing files")
    planned = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise WorkspaceError("file needs path and content")
        deleted = item.get("deleted") is True
        if not deleted and not isinstance(item.get("content"), str):
            raise WorkspaceError("file needs path and content")
        planned.append((_safe(dest, item["path"]), item.get("content") or "", deleted))
    return planned


def _safe(dest, raw):
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts or not path.parts or path.parts == (".",):
        raise WorkspaceError("unsafe path")
    root = dest.resolve()
    target = (dest / path).resolve()
    if target == root or root not in target.parents:
        raise WorkspaceError("unsafe path")
    return target
