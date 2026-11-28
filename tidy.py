"""Tidy the Downloads folder, only when asked: "tidy my downloads", "what would you tidy?", "undo the tidy",
"find duplicate downloads", "remove the duplicates", "clear old installers".

- tidy: loose files at the top of Downloads go into folders by type (Documents, Images, Videos, Music, Archives,
  Installers, Code, Other). Folders, files still downloading and anything changed in the last 10 minutes are left
  alone. A name clash gets " (2)". Every move is logged so "undo" puts things back.
- duplicates: identical files (same size and contents) anywhere in Downloads; "remove" sends the extra copies to
  the Recycle Bin, keeping the oldest.
- installers: .exe/.msi files older than 30 days; "clear" sends them to the Recycle Bin.
Nothing is ever deleted outright: removals go to the Recycle Bin.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import re
import shutil
import time
from pathlib import Path

from settings import DATA, log, read_json, write_json

LOG = DATA / "tidy_log.json"
RECENT_SECONDS = 600
INSTALLER_DAYS = 30
CATEGORIES = {
    "Documents": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".ppt", ".pptx", ".odp", ".xls", ".xlsx",
                  ".ods", ".csv", ".epub", ".tex"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".tif", ".tiff", ".ico", ".avif"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".flv", ".m4v"},
    "Music": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "Installers": {".exe", ".msi", ".msix", ".appx", ".msixbundle", ".appxbundle", ".apk"},
    "Code": {".py", ".ipynb", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".cs", ".html", ".css", ".json", ".xml",
             ".sql", ".sh", ".bat", ".ps1", ".jar", ".kt", ".go", ".rs"},
}
PARTIAL = {".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload"}


def downloads() -> Path:
    try:
        import tools
        return Path(tools._known_folders()["downloads"])
    except Exception:
        return Path.home() / "Downloads"


def _category(p: Path) -> str:
    ext = p.suffix.lower()
    return next((c for c, exts in CATEGORIES.items() if ext in exts), "Other")


def _loose_files(root: Path) -> list[Path]:
    now = time.time()
    out = []
    for p in root.iterdir():
        try:
            if (p.is_file() and p.suffix.lower() not in PARTIAL and not p.name.startswith(("~$", "."))
                    and p.name.lower() != "desktop.ini" and now - p.stat().st_mtime > RECENT_SECONDS):
                out.append(p)
        except OSError:
            continue
    return out


def _free_name(dest: Path) -> Path:
    if not dest.exists():
        return dest
    i = 2
    while True:
        cand = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if not cand.exists():
            return cand
        i += 1


def plan(root: Path | None = None) -> dict[str, list[Path]]:
    root = root or downloads()
    groups: dict[str, list[Path]] = {}
    for p in _loose_files(root):
        groups.setdefault(_category(p), []).append(p)
    return groups


def _summary(groups: dict[str, list[Path]]) -> str:
    return ", ".join(f"{len(v)} to {k}" for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1])))


def preview(root: Path | None = None) -> str:
    groups = plan(root)
    if not groups:
        return "Downloads is already tidy: no loose files to sort."
    n = sum(len(v) for v in groups.values())
    return f"I'd sort {n} loose files: {_summary(groups)}. Folders and recent downloads stay put. Say 'tidy it' to go ahead."


def tidy(root: Path | None = None) -> str:
    root = root or downloads()
    groups = plan(root)
    if not groups:
        return "Downloads is already tidy: no loose files to sort."
    moves = []
    for cat, files in groups.items():
        folder = root / cat
        folder.mkdir(exist_ok=True)
        for p in files:
            dest = _free_name(folder / p.name)
            try:
                shutil.move(str(p), str(dest))
                moves.append([str(p), str(dest)])
            except OSError as e:
                log.info("tidy: couldn't move a file (%s)", type(e).__name__)
    history = read_json(LOG, {"runs": []})
    history["runs"] = (history.get("runs", []) + [{"time": time.time(), "moves": moves}])[-10:]
    write_json(LOG, history)
    log.info("tidy: moved %d files", len(moves))
    left = sum(len(v) for v in groups.values()) - len(moves)
    return (f"Tidied {len(moves)} files: {_summary(groups)}."
            + (f" {left} couldn't be moved (probably open in another app)." if left else "")
            + " Say 'undo the tidy' to put them back.")


def undo() -> str:
    history = read_json(LOG, {"runs": []})
    if not history.get("runs"):
        return "There's no tidy to undo."
    run = history["runs"].pop()
    back = 0
    for src, dest in reversed(run["moves"]):
        s, d = Path(src), Path(dest)
        if d.exists() and not s.exists():
            try:
                shutil.move(str(d), str(s))
                back += 1
            except OSError:
                pass
    for folder in {Path(dest).parent for _, dest in run["moves"]}:
        try:
            folder.rmdir()  # only if it's empty again
        except OSError:
            pass
    write_json(LOG, history)
    return f"Put {back} of {len(run['moves'])} files back where they were."


def _hash(p: Path) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def duplicates(root: Path | None = None) -> list[list[Path]]:
    root = root or downloads()
    by_size: dict[int, list[Path]] = {}
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            p = Path(dirpath) / fn
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size > 0 and p.suffix.lower() not in PARTIAL:
                by_size.setdefault(size, []).append(p)
    groups = []
    for same in by_size.values():
        if len(same) < 2:
            continue
        by_hash: dict[str, list[Path]] = {}
        for p in same:
            try:
                by_hash.setdefault(_hash(p), []).append(p)
            except OSError:
                continue
        groups += [sorted(g, key=_keep_first) for g in by_hash.values() if len(g) > 1]
    return groups


_COPY_NAME = re.compile(r"^copy of |[ _-]+copy\b| \(\d+\)$|_\d$", re.I)


def _keep_first(p: Path):
    """The copy to keep sorts first: a name that doesn't look like a copy, then the oldest, then the shortest."""
    return (bool(_COPY_NAME.search(p.stem)), p.stat().st_mtime, len(p.name))


def _mb(paths) -> float:
    return sum(p.stat().st_size for p in paths if p.exists()) / 1e6


def recycle(paths: list[Path]) -> int:
    """Send files to the Recycle Bin. Returns how many went."""
    if not paths:
        return 0
    import tools
    names = "\0".join(str(p) for p in paths) + "\0"
    op = tools._SHFILEOPSTRUCTW(None, 3, names + "\0", None, 0x40 | 0x10 | 0x4 | 0x400, 0, None, None)
    ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return sum(1 for p in paths if not p.exists())


def find_duplicates(remove: bool = False, root: Path | None = None) -> str:
    groups = duplicates(root)
    if not groups:
        return "No duplicate files in Downloads."
    extra = [p for g in groups for p in g[1:]]
    if not remove:
        examples = "; ".join(f"{g[0].name} ×{len(g)}" for g in groups[:4])
        return (f"{len(groups)} sets of duplicates, {len(extra)} extra copies taking {_mb(extra):.0f} MB ({examples}"
                f"{'…' if len(groups) > 4 else ''}). Say 'remove the duplicates' to send the extra copies to the "
                "Recycle Bin (one copy of each is kept).")
    mb = _mb(extra)
    gone = recycle(extra)
    return f"Sent {gone} duplicate copies ({mb:.0f} MB) to the Recycle Bin; one copy of each file is kept."


def old_installers(clear: bool = False, root: Path | None = None) -> str:
    root = root or downloads()
    cutoff = time.time() - INSTALLER_DAYS * 86400
    found = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            p = Path(dirpath) / fn
            try:
                if p.suffix.lower() in (".exe", ".msi", ".msix", ".appx") and p.stat().st_mtime < cutoff:
                    found.append(p)
            except OSError:
                continue
    if not found:
        return f"No installers older than {INSTALLER_DAYS} days in Downloads."
    if not clear:
        names = ", ".join(p.name for p in found[:5])
        return (f"{len(found)} installers older than {INSTALLER_DAYS} days ({_mb(found):.0f} MB): {names}"
                f"{'…' if len(found) > 5 else ''}. Say 'clear them' to send them to the Recycle Bin.")
    mb = _mb(found)
    gone = recycle(found)
    return f"Sent {gone} old installers ({mb:.0f} MB) to the Recycle Bin."
