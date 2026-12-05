"""Apply the satellite's exact text edits as a validated batch."""
from __future__ import annotations

from pathlib import Path
from threading import Lock

from web_tools.paths import atomic_write

_edit_lock = Lock()


def _edit_path(root: Path, name: str) -> Path:
    path = root / name
    if '..' in path.parts or '.git' in path.parts or any(item.is_symlink() for item in (path, *path.parents)):
        raise ValueError("An edit requires a regular file outside Git metadata and symbolic links")
    path = path.resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("An edit requires an existing regular file in the installation")
    return path


def edit_files(args: dict, root: Path) -> dict:
    """Validate every edit before writing and restore our writes after a failed commit."""
    edits = args.get('edits')
    if set(args) != {'edits'} or not isinstance(edits, list) or not edits:
        raise ValueError("Expected a nonempty edits array")
    with _edit_lock:
        original = {}
        updated = {}
        for index, edit in enumerate(edits):
            if (not isinstance(edit, dict) or set(edit) != {'path', 'old_text', 'new_text'}
                    or not all(isinstance(value, str) for value in edit.values())
                    or not edit['path'].strip() or not edit['old_text']):
                raise ValueError(f"Invalid arguments for edit {index + 1}")
            path = _edit_path(root, edit['path'])
            if path not in original:
                original[path] = path.read_bytes()
                updated[path] = original[path].decode('utf-8')
            before, after = edit['old_text'], edit['new_text']
            content = updated[path]
            if (before not in content and '\n' in before and '\r' not in before + after
                    and '\r\n' in content and not any(c in content.replace('\r\n', '') for c in '\r\n')):
                before, after = before.replace('\n', '\r\n'), after.replace('\n', '\r\n')
            if content.count(before) != 1:
                raise ValueError(f"Edit {index + 1} requires exactly one match")
            updated[path] = content.replace(before, after, 1)
        written = []
        try:
            for path, content in updated.items():
                if _edit_path(root, str(path)).read_bytes() != original[path]:
                    raise ValueError("A file changed during edit validation")
                encoded = content.encode('utf-8')
                if encoded != original[path]:
                    atomic_write(path, encoded, mode=path.stat().st_mode & 0o777)
                    written.append(path)
        except (OSError, ValueError):
            for path in reversed(written):
                if path.read_bytes() == updated[path].encode('utf-8'):
                    atomic_write(path, original[path], mode=path.stat().st_mode & 0o777)
            raise
        return {'status': 'ok', 'changed': bool(written), 'changed_files': [str(path) for path in written],
                'edits_applied': len(edits), 'publication_changed': False}
