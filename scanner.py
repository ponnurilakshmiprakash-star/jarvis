"""Scan a page with the webcam: "scan this", "add another page", "scan this as physics record".

Hold the page up to the camera (or lay it flat under it). JARVIS takes a short burst, keeps the sharpest frame
where it can see the page's four corners, straightens it, evens out the lighting so the paper comes out white,
and saves a PDF in Documents\\JARVIS Scans. "Add another page" appends to the latest scan (within 15 minutes).
Only runs when asked; the photos aren't kept apart from the PDF.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import time
from pathlib import Path

from settings import DATA, env, log, read_json, write_json

STATE = DATA / "scanner.json"
APPEND_MINUTES = 15


def scans_dir() -> Path:
    custom = env("JARVIS_SCANS_DIR", "")
    if custom:
        d = Path(os.path.expandvars(os.path.expanduser(custom)))
    else:
        import settings
        d = settings.documents_dir() / "JARVIS Scans"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _burst(seconds: float = 1.6):
    """Frames from the camera: from the shared stream if it's running, else a fresh high-resolution capture."""
    import cv2
    import camera
    frames = []
    if camera.HUB.frame() is not None:
        end = time.time() + seconds
        while time.time() < end:
            f = camera.HUB.frame()
            if f is not None:
                frames.append(f.copy())
            time.sleep(0.12)
        return frames
    cap = cv2.VideoCapture(camera.INDEX, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        return []
    try:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
        t0 = time.time()
        while time.time() - t0 < 1.0:  # exposure and focus settle
            cap.read()
        end = time.time() + seconds
        while time.time() < end:
            ok, f = cap.read()
            if ok and f is not None:
                frames.append(f)
        return frames
    finally:
        cap.release()


def _order(pts):
    import numpy as np
    pts = pts.reshape(4, 2).astype("float32")
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype="float32")


def find_page(frame):
    """The page's four corners (ordered), or None."""
    import cv2
    h, w = frame.shape[:2]
    scale = 800 / max(h, w)
    small = cv2.resize(frame, (int(w * scale), int(h * scale)))
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    best = None
    for lo, hi in ((50, 150), (30, 90), (75, 200)):
        edges = cv2.dilate(cv2.Canny(gray, lo, hi), None, iterations=2)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:6]:
            area = cv2.contourArea(c)
            if area < 0.12 * small.shape[0] * small.shape[1]:
                break
            approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                if best is None or area > best[0]:
                    best = (area, approx)
                break
    return None if best is None else _order(best[1] / scale)


def _sharpness(frame) -> float:
    import cv2
    return float(cv2.Laplacian(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


def straighten(frame, corners):
    import cv2
    import numpy as np
    tl, tr, br, bl = corners
    width = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    height = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype="float32")
    return cv2.warpPerspective(frame, cv2.getPerspectiveTransform(corners, dst), (width, height))


def clean(img, color: bool = False):
    """Even out shadows and lighting so the paper is white and the ink dark."""
    import cv2
    import numpy as np
    if color:
        out = []
        for ch in cv2.split(img):
            bg = cv2.medianBlur(cv2.dilate(ch, np.ones((7, 7), np.uint8)), 31)
            out.append(cv2.normalize(255 - cv2.absdiff(ch, bg), None, 0, 255, cv2.NORM_MINMAX))
        return cv2.merge(out)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bg = cv2.medianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), 31)
    flat = 255 - cv2.absdiff(gray, bg)
    flat = cv2.normalize(flat, None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)
    # paper to pure white, ink darker: stretch 60..230 to 0..255
    return np.clip((flat - 60) * (255 / 170), 0, 255).astype(np.uint8)


def best_page(frames):
    """(cleaned image, found the page's corners?) from a burst of frames."""
    found = [(f, c) for f in frames if (c := find_page(f)) is not None]
    if found:
        frame, corners = max(found, key=lambda fc: _sharpness(fc[0]))
        return straighten(frame, corners), True
    return max(frames, key=_sharpness), False


def _safe_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', " ", name).strip()[:80]


def scan(action: str = "new", name: str = "", color: bool = False) -> str:
    import cv2
    from PIL import Image
    st = read_json(STATE, {})
    last = Path(st["path"]) if st.get("path") else None
    append = action == "add" and last and last.exists() and time.time() - st.get("time", 0) < APPEND_MINUTES * 60
    frames = _burst()
    if not frames:
        import camera
        return camera.UNAVAILABLE
    if float(frames[-1].mean()) < 12:
        return "The webcam picture is black: the lens may be covered or the room is too dark."
    page, found = best_page(frames)
    img = clean(page, color)
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if img.ndim == 3 else img).convert("RGB")
    if append:
        from pypdf import PdfReader, PdfWriter
        path = last
        page_pdf = path.with_suffix(".page.pdf")
        pil.save(page_pdf, "PDF", resolution=150)
        writer = PdfWriter()
        writer.append(str(path))
        writer.append(str(page_pdf))
        tmp = path.with_suffix(".tmp.pdf")
        with open(tmp, "wb") as f:
            writer.write(f)
        writer.close()
        page_pdf.unlink(missing_ok=True)
        os.replace(tmp, path)
        pages = len(PdfReader(str(path)).pages)
    else:
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H%M")
        path = scans_dir() / (f"{_safe_name(name)} {stamp}.pdf" if name else f"Scan {stamp}.pdf")
        pil.save(path, "PDF", resolution=150)
        pages = 1
    write_json(STATE, {"path": str(path), "time": time.time(), "pages": pages})
    log.info("scanner: saved %d page(s), corners found: %s", pages, found)
    tip = "" if found else (" I couldn't see all four corners of the page, so I kept the whole picture; for a "
                            "straighter scan, hold the page flat against a darker background with its edges in view.")
    return (f"Added page {pages} to {path}.{tip} Say 'add another page' for the next one." if append
            else f"Scanned into {path}.{tip} Say 'add another page' to add more.")
