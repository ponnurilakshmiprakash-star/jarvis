"""Read text on the screen with Windows' built-in OCR: offline, free and quick (a fraction of a second).

Much faster and more reliable than sending a screenshot to an AI model just to find a button or read some text,
and it works the same with the offline brain.
"""
from __future__ import annotations

import asyncio
import io
import re
from dataclasses import dataclass

from PIL import Image, ImageGrab


@dataclass
class Line:
    text: str
    x: int   # bounding box in real screen pixels
    y: int
    w: int
    h: int
    words: list[tuple[str, int, int, int, int]]

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2


async def _recognize(png: bytes, language: str = ""):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    bitmap = await (await BitmapDecoder.create_async(stream)).get_software_bitmap_async()
    engine = None
    if language:
        try:
            engine = OcrEngine.try_create_from_language(Language(language))
        except Exception:
            engine = None
    engine = engine or OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("Windows OCR has no language installed (Settings > Time & language > Language).")
    return await engine.recognize_async(bitmap)


def read(image: Image.Image | None = None, region: tuple[int, int, int, int] | None = None,
         language: str = "") -> list[Line]:
    """OCR the screen (or `image`); `region` = (left, top, right, bottom) in screen pixels."""
    img = image if image is not None else ImageGrab.grab(bbox=region, all_screens=False)
    ox, oy = (region[0], region[1]) if region and image is None else (0, 0)
    scale = 1.0
    if img.width < 1200:  # small text reads better a bit bigger
        scale = 2.0
        img = img.resize((img.width * 2, img.height * 2))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    result = asyncio.run(_recognize(buf.getvalue(), language))
    lines = []
    for line in result.lines:
        words = []
        for w in line.words:
            r = w.bounding_rect
            words.append((w.text, int(r.x / scale) + ox, int(r.y / scale) + oy,
                          max(1, int(r.width / scale)), max(1, int(r.height / scale))))
        if not words:
            continue
        x0 = min(w[1] for w in words)
        y0 = min(w[2] for w in words)
        x1 = max(w[1] + w[3] for w in words)
        y1 = max(w[2] + w[4] for w in words)
        lines.append(Line(line.text, x0, y0, x1 - x0, y1 - y0, words))
    return lines


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


def find(lines: list[Line], target: str) -> list[tuple[str, int, int]]:
    """Where `target` appears: (matched text, center x, center y), best matches first (exact > starts > contains),
    then top-to-bottom. Matches whole lines and runs of consecutive words."""
    want = _norm(target)
    if not want:
        return []
    hits: list[tuple[int, int, int, str, int, int]] = []
    for line in lines:
        words = line.words
        for i in range(len(words)):
            for j in range(i, min(len(words), i + 8)):
                text = " ".join(w[0] for w in words[i:j + 1])
                n = _norm(text)
                if not n:
                    continue
                rank = 0 if n == want else 1 if n.startswith(want) else 2 if want in n else None
                if rank is None:
                    continue
                x0 = words[i][1]
                y0 = min(w[2] for w in words[i:j + 1])
                x1 = words[j][1] + words[j][3]
                y1 = max(w[2] + w[4] for w in words[i:j + 1])
                hits.append((rank, len(n), y0, text, (x0 + x1) // 2, (y0 + y1) // 2))
                if rank == 0:
                    break
    hits.sort(key=lambda h: (h[0], h[1], h[2]))
    out, seen = [], set()
    for _, _, _, text, cx, cy in hits:
        key = (cx // 10, cy // 10)
        if key not in seen:
            seen.add(key)
            out.append((text, cx, cy))
    return out
