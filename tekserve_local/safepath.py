"""Path and filename safety: the only place URL input is turned into filesystem paths."""

from __future__ import annotations

import os
import urllib.parse

IS_WINDOWS = os.name == "nt"

# Names Windows treats as devices regardless of extension (CON, NUL.txt, ...).
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}
_BAD_FILENAME_CHARS = set('<>:"/\\|?*')
MAX_NAME_BYTES = 200  # leaves headroom for " (n)" suffixes under the common 255-byte limit

TEMP_PREFIX = ".tekserve-"
TEMP_SUFFIX = ".part"


class PathError(ValueError):
    """The request path is malformed or tries to leave the shared folder."""


def is_temp_name(name: str) -> bool:
    """In-flight upload files. Hidden from listings and never served."""
    return name.startswith(TEMP_PREFIX) and name.endswith(TEMP_SUFFIX)


def split_url_path(raw_path: str, *, lenient_last: bool = False) -> list[str]:
    """Decode a URL path into safe components. Raises PathError on anything suspicious.

    With lenient_last=True the final component is only checked for traversal tricks. Upload
    handling uses this because the filename is then rewritten by sanitize_filename(), which
    turns Windows-hostile names ('a:b.txt', 'CON.txt') into safe ones instead of rejecting them.
    """
    try:
        decoded = urllib.parse.unquote(raw_path, errors="strict")
    except UnicodeDecodeError as exc:
        raise PathError("bad encoding") from exc
    if "\x00" in decoded:
        raise PathError("NUL in path")

    comps = decoded.split("/")
    parts: list[str] = []
    for index, comp in enumerate(comps):
        if comp in ("", "."):
            continue
        if comp == "..":
            raise PathError("parent reference")
        if "\\" in comp:
            raise PathError("backslash in path")
        if comp.strip(" .") == "":
            raise PathError("dot-only component")  # '...', '.. ' normalise to '..' on Windows
        if IS_WINDOWS and not (lenient_last and index == len(comps) - 1):
            if ":" in comp:
                raise PathError("colon in path")  # drive letters, alternate data streams
            if comp.split(".")[0].strip().upper() in _WINDOWS_RESERVED:
                raise PathError("reserved device name")
        parts.append(comp)
    return parts


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def is_inside(root_real: str, candidate: str) -> bool:
    """True if candidate (after resolving symlinks) is root_real or lies beneath it."""
    root_n = os.path.normcase(root_real)
    cand_n = _norm(candidate)
    try:
        return os.path.commonpath([root_n, cand_n]) == root_n
    except ValueError:  # different drives on Windows
        return False


def resolve_parts(root_real: str, parts: list[str]) -> str:
    """Join already-validated components onto the root, refusing symlink escapes."""
    target = os.path.join(root_real, *parts) if parts else root_real
    if not is_inside(root_real, target):
        raise PathError("outside shared folder")
    return target


def resolve(root_real: str, raw_path: str) -> str:
    """Map a URL path to an absolute filesystem path guaranteed to be inside root_real."""
    return resolve_parts(root_real, split_url_path(raw_path))


def sanitize_filename(name: str) -> str:
    """Make an uploaded filename safe on every OS. Raises PathError if nothing usable remains."""
    cleaned = "".join(
        "_" if ch in _BAD_FILENAME_CHARS else ch
        for ch in name
        if ch >= " " and ch != "\x7f"
    )
    cleaned = cleaned.strip(" ").rstrip(". ")  # Windows silently drops trailing dots/spaces
    cleaned = cleaned.lstrip(" ")
    if not cleaned or cleaned.strip(".") == "":
        raise PathError("empty filename")
    if cleaned.split(".")[0].strip().upper() in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    if is_temp_name(cleaned):
        cleaned = "_" + cleaned

    stem, ext = os.path.splitext(cleaned)
    if len(cleaned.encode("utf-8")) > MAX_NAME_BYTES:
        ext = ext[:20]
        budget = MAX_NAME_BYTES - len(ext.encode("utf-8"))
        stem = stem.encode("utf-8")[:budget].decode("utf-8", "ignore")
        cleaned = (stem or "file") + ext
    return cleaned


def claim_unique_file(directory: str, name: str) -> tuple[str, str]:
    """Atomically reserve an unused filename in `directory`.

    Creates an empty placeholder with O_EXCL so two concurrent uploads of the same
    name can never pick the same target. Returns (final_name, final_path).
    """
    stem, ext = os.path.splitext(name)
    for attempt in range(0, 10000):
        candidate = name if attempt == 0 else f"{stem} ({attempt}){ext}"
        path = os.path.join(directory, candidate)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o666)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate, path
    raise OSError("could not find a free filename")
