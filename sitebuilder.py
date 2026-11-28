"""Websites: JARVIS builds a complete one-page website from a description, shows it in the browser, changes it
when you ask, and puts it on the internet only when you say "publish it" (and then say yes once more).

  "build a website for my tiffin service: menu, prices, timings, WhatsApp order button"
  "make the header green and add a gallery section", "add my photo C:\\...\\shop.jpg", "undo that change"
  "show me the website", "list my websites", "publish the tiffin website", "take the tiffin website down"

Sites live in Documents\\JARVIS Sites\\<name>\\ (index.html, images\\, and .versions\\ with every earlier
version). Each is one self-contained page: no outside scripts or trackers. To write or change a page, your
request (and the current page, when changing it) goes to the AI that writes it.

Publishing copies the site into the GitHub Pages repository JARVIS already uses for its privacy page
(the site\\ folder, a git clone) under sites\\<name>\\, then commits and pushes. The page becomes public at
https://<you>.github.io/<repo>/sites/<name>/. Taking it down removes it the same way. Git asks GitHub for your
sign-in itself if it needs to; JARVIS never handles that sign-in.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path

from settings import HERE, documents_dir, env, log, read_json, write_json

PAGES_REPO = Path(env("JARVIS_PAGES_REPO") or HERE / "site")
MAX_PAGE = 200_000
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"}
NO_WINDOW = 0x08000000
FILLER = {"a", "an", "the", "website", "site", "web", "page", "for", "my", "our", "build", "make", "create",
          "landing", "one", "simple", "personal", "new", "of", "to", "me", "please", "with"}
SYSTEM = (
    "You are an expert web designer and front-end developer. Build a complete, modern, responsive single-page "
    "website as ONE self-contained HTML file: semantic HTML5, all CSS in one <style> tag (CSS variables, flexbox/grid, "
    "mobile-first, works from 320px wide, good contrast, readable type, smooth scrolling), and only minimal vanilla "
    "JavaScript inline if truly needed (a mobile menu). No external scripts, frameworks, analytics or trackers; "
    "Google Fonts via <link> is allowed. Include <title>, meta description, viewport and Open Graph tags, a "
    "favicon as an inline SVG data URI, a sticky header with section links, a strong hero with a clear call to "
    "action, the sections the owner asked for, and a footer. Use real content from the description; where details "
    "are missing write sensible placeholders in [square brackets] for the owner to fill in, never invented "
    "phone numbers, addresses, prices, reviews or awards. For images use only the image files the owner provided "
    "(given as relative paths) or tasteful CSS gradients, shapes and emoji; never hot-link stock photos. WhatsApp "
    "buttons use https://wa.me/<number>; phone links use tel:. Output ONLY the HTML document, starting with "
    "<!DOCTYPE html>.")
EDIT_SYSTEM = (
    "You edit an existing single-file website. Apply exactly the owner's requested change, keep everything else "
    "(content, structure, style) unless the change needs it, and keep the same rules: one self-contained HTML file, "
    "inline CSS, no external scripts or trackers, responsive, no invented facts. Output ONLY the complete updated "
    "HTML document, starting with <!DOCTYPE html>.")


class SiteError(RuntimeError):
    pass


# ---------------------------------------------------------------- where sites live
def root() -> Path:
    d = Path(env("JARVIS_SITES_DIR") or documents_dir() / "JARVIS Sites")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:40].strip("-") or "my-site"


def _sites() -> list[Path]:
    return sorted((p for p in root().iterdir() if (p / "index.html").exists()),
                  key=lambda p: (p / "index.html").stat().st_mtime, reverse=True)


def _pick(name: str = "") -> Path:
    sites = _sites()
    if not sites:
        raise SiteError("You don't have any websites yet. Say 'build a website for ...'.")
    w = _slug(name) if name and name.strip().lower() not in ("it", "this", "that", "the website", "my website",
                                                             "last", "latest") else ""
    if not w:
        return sites[0]
    exact = [p for p in sites if p.name == w]
    if exact:
        return exact[0]
    words = [x for x in w.split("-") if len(x) > 2 and x not in ("site", "website", "web", "page", "the", "my")]
    hits = [p for p in sites if words and all(x in p.name for x in words)] or \
           [p for p in sites if any(x in p.name for x in words)]
    if not hits:
        raise SiteError(f"No website called '{name}'. You have: {', '.join(p.name for p in sites)}.")
    return hits[0]


def _meta(site: Path) -> dict:
    return read_json(site / "site.json", {})


def _save_meta(site: Path, meta: dict):
    write_json(site / "site.json", meta)


def _clean(html: str) -> str:
    html = html.strip()
    m = re.search(r"```(?:html)?\s*(.*?)```", html, re.S | re.I)
    if m and "<html" in m.group(1).lower():
        html = m.group(1).strip()
    start = re.search(r"<!DOCTYPE html|<html", html, re.I)
    if not start:
        raise SiteError("The AI didn't return a web page. Please try again.")
    html = html[start.start():]
    end = html.lower().rfind("</html>")
    if end == -1:
        raise SiteError("The page came back cut off (too long). Ask for a simpler page or fewer sections.")
    html = html[:end + 7]
    if not html.lower().startswith("<!doctype"):
        html = "<!DOCTYPE html>\n" + html
    if len(html) > MAX_PAGE:
        raise SiteError("The page came back far too big. Please try again.")
    return html + "\n"


def _images(site: Path) -> list[str]:
    folder = site / "images"
    return sorted(f"images/{p.name}" for p in folder.iterdir()) if folder.exists() else []


def _versions(site: Path) -> list[Path]:
    """Earlier versions, oldest first (index-YYYYmmdd-HHMMSS[-NN].html)."""
    folder = site / ".versions"
    if not folder.exists():
        return []

    def order(p: Path):
        m = re.match(r"index-(\d{8}-\d{6})(?:-(\d+))?$", p.stem)
        return (m.group(1), int(m.group(2) or 1)) if m else (p.stem, 0)
    return sorted(folder.glob("index-*.html"), key=order)


def _backup(site: Path) -> Path:
    versions = site / ".versions"
    versions.mkdir(exist_ok=True)
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 1
    dest = versions / f"index-{stamp}.html"
    while dest.exists():   # two changes in the same second
        n += 1
        dest = versions / f"index-{stamp}-{n:02d}.html"
    shutil.copy2(site / "index.html", dest)
    for p in _versions(site)[:-30]:   # keep the last 30 versions
        p.unlink()
    return dest


def _ai(prompt: str, system: str) -> str:
    import brain
    try:
        return brain.complete(prompt, system, max_tokens=16000, timeout=240)
    except Exception as e:
        raise SiteError(f"I couldn't reach an AI to write the page ({type(e).__name__}).") from None


# ---------------------------------------------------------------- building and changing
def create(description: str, name: str = "") -> str:
    description = (description or "").strip()
    if len(description) < 10:
        return "Tell me what the website is for: the business or person, what to show, and any colours or style."
    html = _clean(_ai(f"Build the website. The owner's description:\n{description}", SYSTEM))
    if not name:   # the page's own title ("Sri Sai Tiffins | Home food" -> sri-sai-tiffins), else the description
        title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
        name = re.split(r"\s+[|–—:-]\s+", title.group(1).strip())[0] if title else ""
        if not name or len(_slug(name)) < 3:
            name = " ".join(w for w in re.findall(r"[A-Za-z0-9]+", description) if w.lower() not in FILLER)[:40]
    base = _slug(name)
    slug, n = base, 2
    while (root() / slug).exists():
        slug, n = f"{base}-{n}", n + 1
    site = root() / slug
    site.mkdir(parents=True)
    (site / "index.html").write_text(html, encoding="utf-8", newline="\n")
    _save_meta(site, {"name": slug, "description": description, "created": time.strftime("%Y-%m-%d %H:%M")})
    log.info("site: built %s (%d bytes)", slug, len(html))
    webbrowser.open((site / "index.html").as_uri())
    return (f"Built the website '{slug}' and opened it in your browser (Documents\\JARVIS Sites\\{slug}). Tell me "
            "what to change, add photos with 'add my photo <file>', and say 'publish it' when you want it online.")


def edit(instructions: str, name: str = "") -> str:
    site = _pick(name)
    if not (instructions or "").strip():
        return "What should I change?"
    current = (site / "index.html").read_text(encoding="utf-8")
    imgs = _images(site)
    prompt = (f"The owner's change: {instructions}\n"
              + (f"Image files available (relative paths): {', '.join(imgs)}\n" if imgs else "")
              + f"\nThe current page:\n{current}")
    html = _clean(_ai(prompt, EDIT_SYSTEM))
    _backup(site)
    (site / "index.html").write_text(html, encoding="utf-8", newline="\n")
    meta = _meta(site)
    meta["edited"] = time.strftime("%Y-%m-%d %H:%M")
    _save_meta(site, meta)
    webbrowser.open((site / "index.html").as_uri())
    live = (" The online copy still shows the old version: say 'publish it' to update it."
            if meta.get("url") else "")
    return f"Changed '{site.name}' and reopened it in your browser (the old version is kept; say 'undo' to go back).{live}"


def undo(name: str = "") -> str:
    site = _pick(name)
    versions = _versions(site)
    if not versions:
        return f"'{site.name}' has no earlier version to go back to."
    last = versions[-1]
    shutil.copy2(last, site / "index.html")
    last.unlink()
    webbrowser.open((site / "index.html").as_uri())
    try:
        when = _dt.datetime.strptime(last.stem[6:21], "%Y%m%d-%H%M%S").strftime("%d %b %H:%M")
    except ValueError:
        when = last.stem
    return f"Put '{site.name}' back to the version from {when} and reopened it."


def add_image(path: str, name: str = "", where: str = "") -> str:
    import tools
    src = tools._resolve(path)
    if not src.is_file():
        return f"I can't find the image '{path}'."
    if src.suffix.lower() not in IMAGE_TYPES:
        return "That isn't an image I can put on a web page (jpg, png, webp, gif or svg)."
    if src.stat().st_size > 8_000_000:
        return "That image is over 8 MB; please use a smaller one."
    site = _pick(name)
    folder = site / "images"
    folder.mkdir(exist_ok=True)
    dest = folder / (_slug(src.stem) + src.suffix.lower())
    shutil.copy2(src, dest)
    rel = f"images/{dest.name}"
    return edit(f"Use the image {rel} {where or 'where it fits best (hero, about or gallery)'}, with a fitting alt "
                "text, object-fit cover and a size that looks good on phones.", site.name)


def preview(name: str = "") -> str:
    site = _pick(name)
    webbrowser.open((site / "index.html").as_uri())
    return f"Opened '{site.name}' in your browser."


def list_sites() -> str:
    sites = _sites()
    if not sites:
        return "No websites yet. Say 'build a website for ...'."
    lines = []
    for p in sites:
        m = _meta(p)
        lines.append(f"{p.name}: {m.get('description', '')[:70]}" + (f" — live at {m['url']}" if m.get("url") else ""))
    return "Your websites:\n" + "\n".join(lines)


# ---------------------------------------------------------------- publishing (GitHub Pages; only on request + yes)
def _git(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    exe = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
    envs = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run([exe, "-C", str(PAGES_REPO), *args], capture_output=True, text=True, timeout=timeout,
                          env=envs, creationflags=NO_WINDOW)


def _pages_url() -> str:
    r = _git("remote", "get-url", "origin", timeout=20)
    m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?\s*$", r.stdout or "")
    if r.returncode or not m:
        raise SiteError("The site folder isn't linked to a GitHub repository, so I can't publish.")
    owner, repo = m.group(1).split("@")[-1], m.group(2)
    return (f"https://{owner.lower()}.github.io/" if repo.lower() == f"{owner.lower()}.github.io"
            else f"https://{owner.lower()}.github.io/{repo}/")


def _push(message: str, path: str) -> str | None:
    """Commit the staged changes under `path` (nothing else) and push. None when done, else why not."""
    r = _git("commit", "-m", message, "--", path)
    if r.returncode and "nothing to commit" not in (r.stdout + r.stderr):
        return "git couldn't save the change: " + (r.stderr or r.stdout).strip()[:200]
    r = _git("push", timeout=180)
    if r.returncode:
        err = (r.stderr or r.stdout).strip()
        log.warning("site: push failed: %s", err[:300])
        hint = (" Git needs your GitHub sign-in: open a terminal in the site folder and run 'git push' once."
                if re.search(r"auth|credential|permission|403|terminal prompts disabled", err, re.I) else "")
        return f"Saved locally, but uploading to GitHub failed.{hint}"
    return None


def publish(name: str = "") -> str:
    site = _pick(name)
    if not (PAGES_REPO / ".git").exists():
        return (f"There's no GitHub Pages repository at {PAGES_REPO}, so I can't publish. (Set JARVIS_PAGES_REPO to "
                "a git clone of a GitHub Pages repository.)")
    url = _pages_url() + f"sites/{site.name}/"
    import safety
    meta = _meta(site)
    again = "Update the public copy of" if meta.get("url") else "Publish"
    if not safety.confirm(f"{again} the website '{site.name}' on the internet at {url}? Anyone with the link can "
                          "see it."):
        return "Not published."
    r = _git("status", "--porcelain", timeout=30)
    if r.returncode:
        return "git isn't working in the site folder: " + (r.stderr or "").strip()[:200]
    dest = PAGES_REPO / "sites" / site.name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(site, dest, ignore=shutil.ignore_patterns(".versions", "site.json", "*.tmp"))
    r = _git("add", "--", f"sites/{site.name}")
    if r.returncode:
        return "git couldn't add the site: " + (r.stderr or "").strip()[:200]
    problem = _push(f"Publish website {site.name}", f"sites/{site.name}")
    if problem:
        return problem
    meta.update(url=url, published=time.strftime("%Y-%m-%d %H:%M"))
    _save_meta(site, meta)
    log.info("site: published %s", site.name)
    return f"Published. '{site.name}' will be live at {url} in a minute or two (GitHub Pages takes a moment)."


def unpublish(name: str = "") -> str:
    site = _pick(name)
    dest = PAGES_REPO / "sites" / site.name
    if not dest.exists():
        return f"'{site.name}' isn't published."
    import safety
    if not safety.confirm(f"Take the website '{site.name}' off the internet? (Your copy on the laptop stays.)"):
        return "Left it online."
    r = _git("rm", "-r", "-q", "--", f"sites/{site.name}")
    if r.returncode:
        return "git couldn't remove it: " + (r.stderr or "").strip()[:200]
    problem = _push(f"Remove website {site.name}", f"sites/{site.name}")
    if problem:
        return problem
    meta = _meta(site)
    meta.pop("url", None)
    meta["unpublished"] = time.strftime("%Y-%m-%d %H:%M")
    _save_meta(site, meta)
    return f"Took '{site.name}' offline (it may take a minute to disappear). Your copy on the laptop is unchanged."


# ---------------------------------------------------------------- the tool
def website(action: str = "list", description: str = "", name: str = "", change: str = "", image_path: str = "",
            where: str = "") -> str:
    action = (action or "list").lower().strip()
    try:
        if action in ("create", "build"):
            return create(description, name)
        if action in ("edit", "change"):
            return edit(change or description, name)
        if action == "undo":
            return undo(name)
        if action == "add_image":
            return add_image(image_path, name, where)
        if action in ("preview", "show", "open"):
            return preview(name)
        if action == "publish":
            return publish(name)
        if action == "unpublish":
            return unpublish(name)
        if action == "folder":
            site = _pick(name) if _sites() else root()
            os.startfile(site)
            return f"Opened the folder for '{site.name}'."
        return list_sites()
    except SiteError as e:
        return str(e)
    except subprocess.TimeoutExpired:
        return "git took too long (maybe it's waiting for a GitHub sign-in). Try 'git push' in the site folder once."

