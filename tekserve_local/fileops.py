"""Delete and rename inside the shared folder. Every path goes through safepath first."""

from __future__ import annotations

import errno
import os
import stat
from typing import List

from tekserve_local import safepath
from tekserve_local.safepath import PathError


class FileOpError(Exception):
    """An operation that failed for a reason worth telling the user. Carries an HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _locate(root: str, parts: List[str]) -> tuple[str, str, str]:
    """Return (parent_dir, name, full_path) for an existing entry, without following a final symlink."""
    if not parts:
        raise FileOpError(400, "The shared folder itself cannot be changed")
    try:
        parent = safepath.resolve_parts(root, parts[:-1])  # resolves and bounds-checks the parent chain
    except PathError:
        raise FileOpError(400, "Invalid path")
    name = parts[-1]
    if safepath.is_temp_name(name):
        raise FileOpError(404, "Not found")
    full = os.path.join(parent, name)
    try:
        os.lstat(full)
    except FileNotFoundError:
        raise FileOpError(404, "Not found")
    except OSError:
        raise FileOpError(404, "Not found")
    return parent, name, full


def delete_entry(root: str, parts: List[str]) -> str:
    """Delete a file, a link, or an EMPTY folder. Returns the deleted name."""
    _, name, full = _locate(root, parts)
    try:
        mode = os.lstat(full).st_mode
        if stat.S_ISDIR(mode):
            os.rmdir(full)
        else:
            try:
                os.unlink(full)
            except (IsADirectoryError, PermissionError):
                if os.path.isdir(full):  # directory symlink/junction on Windows
                    os.rmdir(full)
                else:
                    raise
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST) or getattr(exc, "winerror", None) == 145:
            raise FileOpError(409, "Folder is not empty - delete its contents first")
        if isinstance(exc, PermissionError):
            raise FileOpError(403, "Permission denied")
        raise FileOpError(500, "Could not delete")
    return name


def _no_clobber_rename(src: str, dst: str) -> None:
    """Rename that never replaces an existing entry, even if one appears between check and move."""
    if os.name == "nt":
        os.rename(src, dst)  # Windows already refuses to replace an existing target
        return
    if not os.path.islink(src) and not os.path.isdir(src):
        try:
            os.link(src, dst)  # atomic, fails with FileExistsError instead of overwriting
        except FileExistsError:
            raise
        except OSError:
            pass  # filesystem without hard links: fall through to the plain path below
        else:
            os.unlink(src)
            return
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    os.rename(src, dst)


def rename_entry(root: str, parts: List[str], new_name: str) -> str:
    """Rename an entry within its folder. Returns the final (sanitised) name."""
    parent, name, full = _locate(root, parts)
    try:
        clean = safepath.sanitize_filename(new_name)
    except PathError:
        raise FileOpError(400, "Invalid name")
    if clean == name:
        return name
    target = os.path.join(parent, clean)
    try:
        if os.path.lexists(target):
            # A case-only change on a case-insensitive filesystem points at the same entry: allow it.
            if clean.casefold() == name.casefold() and os.path.samefile(full, target):
                os.rename(full, target)
                return clean
            raise FileOpError(409, f'"{clean}" already exists')
        _no_clobber_rename(full, target)
    except FileOpError:
        raise
    except FileExistsError:
        raise FileOpError(409, f'"{clean}" already exists')
    except PermissionError:
        raise FileOpError(403, "Permission denied")
    except OSError:
        raise FileOpError(500, "Could not rename")
    return clean
