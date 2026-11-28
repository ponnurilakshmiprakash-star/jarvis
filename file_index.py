"""Find files by what's inside them: "find the PDF about normalisation", "where's my bonafide certificate?"

A full-text index (SQLite FTS5, on this laptop only: data/file_index.db) of the text in documents under Desktop,
Documents, Downloads and Pictures: PDFs, Word, PowerPoint, Excel, text/code files, and photos or scans of pages
(read with the built-in Windows OCR). It is built slowly in the background and kept up to date every half hour;
nothing is uploaded. Searching returns the best matches with a short snippet of the matching text.

JARVIS_FILE_INDEX=off turns it off, JARVIS_INDEX_FOLDERS (separated by ;) picks other folders, JARVIS_INDEX_OCR=off
skips reading text in images.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

from settings import DATA, env, log

DB = DATA / "file_index.db"
ENABLED = env("JARVIS_FILE_INDEX", "on").lower() not in ("0", "off", "no", "false")
OCR = env("JARVIS_INDEX_OCR", "on").lower() not in ("0", "off", "no", "false")
RESCAN_MINUTES = 30
MAX_TEXT = 150_000      # characters kept per file
MAX_FILE_MB = 60
MAX_IMAGE_MB = 15
OCR_PER_PASS = 400      # images read per pass (photos are slow to read; the rest wait for the next pass)
SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "__pycache__", ".venv", "venv", "site-packages",
             "cache", ".cache", "temp", "tmp", "jarvis"}
TEXT = {".txt", ".md", ".csv", ".log", ".json", ".py", ".java", ".c", ".cpp", ".h", ".js", ".ts", ".html", ".htm",
        ".xml", ".ini", ".tex", ".rtf", ".sql", ".yaml", ".yml"}
OFFICE = {".docx": "word/document.xml", ".pptx": "ppt/slides/", ".xlsx": "xl/sharedStrings.xml"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
KINDS = {"pdf": {".pdf"}, "word": {".docx", ".doc", ".rtf"}, "slides": {".pptx", ".ppt"},
         "sheet": {".xlsx", ".xls", ".csv"}, "image": IMAGES, "text": TEXT - {".csv", ".rtf"}}
_STOP = set("""a an the of to in on for and or is are was were be my me i find where's where is whats what which
that this those these file files document documents doc pdf about with from show open get locate search any some
please jarvis sir called named containing contains mentions""".split())


def folders() -> list[Path]:
    custom = env("JARVIS_INDEX_FOLDERS", "")
    if custom:
        return [Path(os.path.expandvars(os.path.expanduser(p.strip()))) for p in custom.split(";") if p.strip()]
    try:
        import tools
        known = tools._known_folders()
        out = [Path(known[k]) for k in ("desktop", "documents", "downloads", "pictures") if k in known]
    except Exception:
        home = Path.home()
        out = [home / "Desktop", home / "Documents", home / "Downloads", home / "Pictures"]
    return [p for p in dict.fromkeys(out) if p.exists()]


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB, timeout=10, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, kind TEXT)")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(path UNINDEXED, name, body, "
               "tokenize='unicode61 remove_diacritics 2')")
    return db


# ---------- reading text out of files ----------
def _xml_text(xml: str) -> str:
    xml = re.sub(r"</(?:w:p|a:p|si)>", "\n", xml)
    return re.sub(r"\s+\n", "\n", re.sub(r"<[^>]+>", " ", xml)).replace("&amp;", "&").replace("&lt;", "<") \
        .replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


def extract(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in TEXT:
        with open(path, "rb") as f:
            raw = f.read(MAX_TEXT * 2)
        text = raw.decode("utf-8", errors="ignore")
        return re.sub(r"<[^>]+>", " ", text) if ext in (".html", ".htm", ".xml") else text
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        out, total = [], 0
        for page in reader.pages[:60]:
            t = page.extract_text() or ""
            out.append(t)
            total += len(t)
            if total > MAX_TEXT:
                break
        return "\n".join(out)
    if ext in OFFICE:
        with zipfile.ZipFile(path) as z:
            names = sorted(n for n in z.namelist() if n.startswith(OFFICE[ext]) and n.endswith(".xml")) \
                if ext == ".pptx" else [OFFICE[ext]]
            return "\n".join(_xml_text(z.read(n).decode("utf-8", errors="ignore")) for n in names if n in z.namelist())
    if ext in IMAGES and OCR:
        from PIL import Image
        import ocr
        with Image.open(path) as im:
            im = im.convert("RGB")
            if max(im.size) > 2600:
                im.thumbnail((2600, 2600))
            text = "\n".join(line.text for line in ocr.read(im))
        return text if len(text.strip()) >= 25 else ""  # a photo with a word or two isn't a document
    return ""


def _kind(ext: str) -> str:
    return next((k for k, exts in KINDS.items() if ext in exts), "other")


class FileIndex:
    def __init__(self):
        self.db: sqlite3.Connection | None = None
        self.lock = threading.Lock()
        self.indexing = False
        self.paused = False
        self.last_pass = 0.0
        self.count = 0
        self._stop = threading.Event()

    def _db(self) -> sqlite3.Connection:
        if self.db is None:
            self.db = _connect()
        return self.db

    def start(self):
        if ENABLED:
            threading.Thread(target=self._run, name="file-index", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        if self._stop.wait(90):  # let JARVIS finish starting up first
            return
        while not self._stop.is_set():
            if not self.paused:
                try:
                    self.index_pass()
                except Exception:
                    log.exception("file index pass failed")
            self._stop.wait(RESCAN_MINUTES * 60)

    def index_pass(self, roots: list[Path] | None = None, throttle: float = 0.02) -> int:
        """Add new and changed files, drop deleted ones. Returns how many files were (re)read."""
        self.indexing = True
        done, ocr_done = 0, 0
        try:
            with self.lock:
                known = {p: (m, s) for p, m, s in self._db().execute("SELECT path, mtime, size FROM files")}
            seen = set()
            for root in roots or folders():
                for dirpath, dirnames, filenames in os.walk(root):
                    dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
                    for fn in filenames:
                        if self._stop.is_set() or self.paused:
                            return done
                        p = Path(dirpath) / fn
                        ext = p.suffix.lower()
                        if not (ext in TEXT or ext in OFFICE or ext == ".pdf" or ext in IMAGES) or fn.startswith("~$"):
                            continue
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        key = str(p)
                        seen.add(key)
                        if known.get(key) == (st.st_mtime, st.st_size):
                            continue
                        limit = MAX_IMAGE_MB if ext in IMAGES else MAX_FILE_MB
                        if st.st_size > limit * 1_000_000 or st.st_size == 0:
                            continue
                        if ext in IMAGES:
                            if not OCR or ocr_done >= OCR_PER_PASS:
                                seen.discard(key)  # read it next time
                                continue
                            ocr_done += 1
                        try:
                            body = extract(p)[:MAX_TEXT]
                        except Exception as e:
                            log.debug("file index: couldn't read %s (%s)", fn, type(e).__name__)
                            body = ""
                        name = re.sub(r"[_\-.]+", " ", p.stem)
                        with self.lock:
                            db = self._db()
                            db.execute("DELETE FROM docs WHERE path = ?", (key,))
                            db.execute("INSERT INTO docs (path, name, body) VALUES (?, ?, ?)", (key, name, body))
                            db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)",
                                       (key, st.st_mtime, st.st_size, _kind(ext)))
                            done += 1
                            if done % 50 == 0:
                                db.commit()
                        time.sleep(throttle * (10 if ext in IMAGES else 1))
            gone = [p for p in known if p not in seen and not Path(p).exists()]
            with self.lock:
                db = self._db()
                for p in gone:
                    db.execute("DELETE FROM docs WHERE path = ?", (p,))
                    db.execute("DELETE FROM files WHERE path = ?", (p,))
                db.commit()
                self.count = db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            self.last_pass = time.time()
            if done or gone:
                log.info("file index: %d read, %d removed, %d files indexed", done, len(gone), self.count)
            return done
        finally:
            self.indexing = False

    def search(self, query: str, kind: str = "", days: int = 0, limit: int = 8) -> list[dict]:
        words = [w for w in re.findall(r"[\w']+", query.lower()) if w not in _STOP and len(w) > 1]
        if not words:
            return []
        exts = KINDS.get(kind.lower().rstrip("s") if kind else "", None) or KINDS.get(kind.lower(), None)
        since = time.time() - days * 86400 if days else 0

        def run(match: str) -> list:
            sql = ("SELECT d.path, snippet(docs, 2, '[', ']', '…', 14), bm25(docs, 0.0, 6.0, 1.0) AS rank, f.mtime "
                   "FROM docs d JOIN files f ON f.path = d.path WHERE docs MATCH ? AND f.mtime >= ? "
                   "ORDER BY rank LIMIT 60")
            with self.lock:
                return self._db().execute(sql, (match, since)).fetchall()

        quoted = [f'"{w}"*' for w in words]
        rows = run(" AND ".join(quoted)) or run(" OR ".join(quoted))
        out = []
        for path, snip, _rank, mtime in rows:
            if exts and Path(path).suffix.lower() not in exts:
                continue
            if not Path(path).exists():
                continue
            out.append({"path": path, "snippet": " ".join(snip.split())[:220],
                        "modified": _dt.datetime.fromtimestamp(mtime).strftime("%d %b %Y")})
            if len(out) >= limit:
                break
        return out

    def status(self) -> str:
        if not ENABLED:
            return "File search is turned off (JARVIS_FILE_INDEX=off)."
        with self.lock:
            n = self._db().execute("SELECT COUNT(*) FROM files").fetchone()[0]
        where = ", ".join(p.name for p in folders())
        state = "indexing now" if self.indexing else "paused" if self.paused else "up to date"
        return f"{n} files indexed from {where} ({state})."


INDEX = FileIndex()
