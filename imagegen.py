"""Create pictures from a description, and set any picture as the desktop wallpaper.

Image makers, tried in order:
- Google Gemini's image model, if the Gemini key's plan includes image generation (free keys usually don't; that's
  checked once and remembered for a day);
- Pollinations (free). With a free key from enter.pollinations.ai in .env as POLLINATIONS_API_KEY the pictures are
  larger and have no watermark; without one they carry a small "pollinations.ai" mark.
The description is first turned into a detailed prompt by the AI. Pictures are saved in Pictures\\JARVIS.
"""
from __future__ import annotations

import base64
import ctypes
import datetime as _dt
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from settings import DATA, env, log, read_json, write_json

STATE = DATA / "imagegen.json"
SIZES = {"wallpaper": None, "landscape": (1344, 768), "square": (1024, 1024), "portrait": (768, 1344)}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JARVIS"


def pictures_dir() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    try:
        if ctypes.windll.shell32.SHGetFolderPathW(None, 39, None, 0, buf) == 0 and buf.value:  # CSIDL_MYPICTURES
            base = Path(buf.value)
        else:
            base = Path.home() / "Pictures"
    except Exception:
        base = Path.home() / "Pictures"
    d = Path(env("JARVIS_PICTURES_DIR") or base / "JARVIS")
    d.mkdir(parents=True, exist_ok=True)
    return d


def screen_size() -> tuple[int, int]:
    u = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    return u.GetSystemMetrics(0) or 1920, u.GetSystemMetrics(1) or 1080


def _better_prompt(request: str, wallpaper: bool) -> str:
    import brain
    try:
        out = brain.complete(
            "Turn this picture request into one detailed English prompt for an image generator: subject, setting, "
            "style, lighting, colours, composition" + (", wide desktop-wallpaper composition with no text" if wallpaper
                                                       else "") + ". Keep everything the user asked for. Reply with "
            f"only the prompt, under 70 words.\n\nRequest: {request}", max_tokens=300, timeout=20)
        out = out.strip().strip('"')
        return out if 10 < len(out) < 1200 else request
    except Exception:
        return request


def _gemini(prompt: str, size: tuple[int, int]) -> bytes | None:
    key = env("GEMINI_API_KEY") or (env("JARVIS_API_KEY") if "generativelanguage" in
                                    env("JARVIS_BASE_URL", "generativelanguage") else "")
    state = read_json(STATE, {})
    if not key or time.time() < state.get("gemini_off_until", 0):
        return None
    shape = "wide 16:9" if size[0] > size[1] * 1.2 else "tall 9:16" if size[1] > size[0] * 1.2 else "square"
    body = {"contents": [{"parts": [{"text": f"{prompt} ({shape} image)"}]}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}
    model = env("JARVIS_IMAGE_MODEL", "gemini-2.5-flash-image")
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            out = json.load(r)
        for part in out["candidates"][0]["content"]["parts"]:
            if "inlineData" in part:
                return base64.b64decode(part["inlineData"]["data"])
    except urllib.error.HTTPError as e:
        if e.code in (429, 403, 400, 404):  # no image quota on this plan (or no such model): skip it for a day
            state["gemini_off_until"] = time.time() + 86400
            write_json(STATE, state)
            log.info("images: Gemini image generation unavailable (%s); using Pollinations", e.code)
    except Exception as e:
        log.warning("images: Gemini failed: %s", e)
    return None


def _pollinations(prompt: str, size: tuple[int, int]) -> bytes:
    key = env("POLLINATIONS_API_KEY")
    q = {"width": size[0], "height": size[1], "seed": random.randint(1, 10 ** 9), "nologo": "true",
         "model": env("JARVIS_POLLINATIONS_MODEL", "flux")}
    path = urllib.parse.quote(prompt[:900], safe="")
    if key:
        url = f"https://gen.pollinations.ai/image/{path}?{urllib.parse.urlencode(q)}"
        headers = {"User-Agent": UA, "Authorization": f"Bearer {key}"}
    else:
        url = f"https://image.pollinations.ai/prompt/{path}?{urllib.parse.urlencode(q)}"
        headers = {"User-Agent": UA}
    last = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:
                data = r.read(30_000_000)
                kind = r.headers.get("Content-Type", "")
            if not kind.startswith("image/") or len(data) < 5000:
                raise RuntimeError(f"got {kind or 'no image'} instead of a picture")
            return data
        except Exception as e:
            last = e
            time.sleep(3)
    raise RuntimeError(f"the free image service didn't respond ({last})")


def create(description: str, size: str = "landscape", wallpaper: bool = False) -> str:
    if not (description or "").strip():
        return "Say what the picture should show."
    if wallpaper:
        size = "wallpaper"
    w, h = SIZES.get(size) or screen_size()
    if size == "wallpaper" or SIZES.get(size) is None:  # the screen's shape, at a size the services make
        scale = 1344 / max(w, h)
        w, h = int(w * scale) // 16 * 16, int(h * scale) // 16 * 16
    prompt = _better_prompt(description, wallpaper)
    t = time.time()
    data, source = _gemini(prompt, (w, h)), "Gemini"
    if data is None:
        try:
            data, source = _pollinations(prompt, (w, h)), "Pollinations"
        except Exception as e:
            log.warning("images: %s", e)
            return f"Couldn't create the picture: {e}. Try again in a minute."
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(data)).convert("RGB")
    slug = re.sub(r"[^a-z0-9]+", "-", description.lower()).strip("-")[:50] or "picture"
    path = pictures_dir() / f"{_dt.datetime.now():%Y-%m-%d %H%M%S} {slug}.jpg"
    img.save(path, quality=93)
    log.info("images: made a %dx%d picture with %s in %.1f s", img.width, img.height, source, time.time() - t)
    note = "" if source == "Gemini" or env("POLLINATIONS_API_KEY") else " (it has a small pollinations.ai mark)"
    result = f"Created the picture{note}: {path} ({img.width}x{img.height})."
    if wallpaper:
        result += " " + set_wallpaper(str(path))
    else:
        result += " Offer to open it or set it as the wallpaper."
    return result


def set_wallpaper(path: str) -> str:
    import tools
    p = tools._resolve(path) if path else None
    if not p or not p.is_file():
        latest = sorted(pictures_dir().glob("*.jpg"), key=lambda x: x.stat().st_mtime)
        if path or not latest:
            return f"There's no picture at {path}." if path else "Which picture? Give its path."
        p = latest[-1]
    if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
        return f"{p.name} isn't a picture Windows can use as wallpaper."
    if p.suffix.lower() == ".webp":
        from PIL import Image
        jpg = pictures_dir() / f"{p.stem}.jpg"
        Image.open(p).convert("RGB").save(jpg, quality=93)
        p = jpg
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "WallpaperStyle", 0, winreg.REG_SZ, "10")  # fill the screen
            winreg.SetValueEx(k, "TileWallpaper", 0, winreg.REG_SZ, "0")
    except OSError:
        pass
    ok = ctypes.windll.user32.SystemParametersInfoW(20, 0, str(p.resolve()), 3)  # SPI_SETDESKWALLPAPER
    return f"Set {p.name} as the desktop wallpaper." if ok else "Windows didn't accept that picture as the wallpaper."


def current_wallpaper() -> str:
    buf = ctypes.create_unicode_buffer(520)
    ctypes.windll.user32.SystemParametersInfoW(0x73, 520, buf, 0)  # SPI_GETDESKWALLPAPER
    return buf.value
