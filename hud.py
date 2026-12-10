"""The golden holographic orb: a procedurally animated HUD rendered with numpy + Pillow.

Layers (back to front): rotating 3D particle sphere, tilted orbit rings, segmented dial rings with tick marks,
drifting "data fragments", a scanner sweep, and a pulsing core -- then a bloom pass for the glow.
The orb reacts to JARVIS's state: idle, listening (swells with your voice), thinking, working, speaking, retrying.
"""
from __future__ import annotations

import math
import time

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

STATES = {  # spin (rad/s), brightness, fragment speed, base colour
    "idle": (0.22, 0.72, 1.0, (255, 170, 30)),
    "listening": (0.55, 1.00, 1.6, (255, 200, 80)),
    "thinking": (1.25, 0.95, 3.2, (255, 168, 24)),
    "working": (1.80, 1.00, 4.5, (255, 156, 12)),
    "speaking": (0.65, 1.00, 1.9, (255, 190, 60)),
    "retrying": (0.40, 0.85, 1.0, (255, 92, 40)),
}
# Ultron (the offline persona, persona.py): the same orb in a deep machine red, turning a little faster.
ULTRON_STATES = {
    "idle": (0.30, 0.74, 1.3, (230, 28, 22)),
    "listening": (0.70, 1.00, 2.0, (255, 60, 40)),
    "thinking": (1.55, 0.96, 3.8, (220, 20, 16)),
    "working": (2.10, 1.00, 5.0, (205, 14, 10)),
    "speaking": (0.85, 1.00, 2.3, (255, 48, 30)),
    "retrying": (0.40, 0.85, 1.0, (160, 20, 60)),
}
THEME = "jarvis"  # "ultron" switches every orb to ULTRON_STATES (it fades across over a second or so)


class Orb:
    def __init__(self, size: int = 340, quality: float = 1.0, seed: int = 7, grain: bool = True):
        self.S = size
        self.grain = grain  # the page hologram is drawn clean: rings only, no dust and no little blocks
        rng = np.random.default_rng(seed)
        q = max(0.3, quality)
        # --- particle sphere (Fibonacci lattice + jitter) ---
        n = int(420 * q)
        i = np.arange(n) + 0.5
        phi = np.arccos(1 - 2 * i / n)
        theta = math.pi * (1 + 5 ** 0.5) * i
        pts = np.stack([np.cos(theta) * np.sin(phi), np.cos(phi), np.sin(theta) * np.sin(phi)], 1)
        pts += rng.normal(0, 0.035, pts.shape)
        self.pts = pts / np.linalg.norm(pts, axis=1, keepdims=True) * rng.uniform(0.82, 1.0, (n, 1))
        self.p_size = rng.uniform(0.6, 2.1, n)
        self.p_twinkle = rng.uniform(0, 2 * math.pi, n)
        # --- tilted orbit rings (great circles) ---
        self.orbits = [(rng.uniform(0.2, 1.4), rng.uniform(0, math.pi), rng.uniform(0.92, 1.12), rng.choice([-1, 1]))
                       for _ in range(5)]
        self.orbit_u = np.linspace(0, 2 * math.pi, 73, endpoint=True)
        # --- comet swirls: bright heads with long fading tails on tilted planes ---
        self.comets = [(rng.uniform(0.35, 0.95), rng.uniform(0, math.pi), rng.uniform(0.35, 0.85),
                        rng.uniform(0.9, 1.6) * rng.choice([-1, 1]), rng.uniform(0, 2 * math.pi)) for _ in range(4)]
        # --- segmented dial rings: (radius frac, width, [(start, extent)], speed) ---
        self.rings = []
        for r, w, segs, sp in ((0.395, 3, 4, 0.35), (0.425, 1, 7, -0.22), (0.452, 5, 3, 0.15), (0.478, 2, 9, -0.1)):
            starts = np.sort(rng.uniform(0, 360, segs))
            self.rings.append((r, w, [(s, rng.uniform(12, 360 / segs - 6)) for s in starts], sp))
        # --- data fragments: short arcs and little blocks around the shell ---
        m = int(80 * q)
        self.frag = np.stack([rng.uniform(0.30, 0.49, m), rng.uniform(0, 360, m), rng.uniform(2, 16, m),
                              rng.integers(1, 4, m), rng.uniform(-1, 1, m), rng.uniform(0.35, 1.0, m)], 1)
        k = int(110 * q)
        self.blocks = np.stack([rng.uniform(0.18, 0.47, k), rng.uniform(0, 2 * math.pi, k), rng.uniform(1.5, 5.5, k),
                                rng.uniform(1.0, 3.0, k), rng.uniform(-0.6, 0.6, k), rng.uniform(0.3, 1.0, k)], 1)
        # --- animation state ---
        self.phase = 0.0
        self.frag_phase = 0.0
        self.last = time.time()
        self.cur = list(STATES["idle"][:3]) + [list(STATES["idle"][3])]
        self.level = 0.0

    @staticmethod
    def _circle(u, rad, inc, node):
        """Points of a circle of radius rad, tilted by inc and turned by node, as (x, y, depth)."""
        ox, oy = np.cos(u) * rad, np.sin(u) * rad
        oy, oz = oy * math.cos(inc), oy * math.sin(inc)
        return ox * math.cos(node) + oz * math.sin(node), oy, -ox * math.sin(node) + oz * math.cos(node)

    # ------------------------------------------------------------------
    def render(self, state: str = "idle", level: float = 0.0, transparent: bool = False,
               bg=(5, 7, 13)) -> Image.Image:
        now = time.time()
        dt = min(0.1, now - self.last)
        self.last = now
        palette = ULTRON_STATES if THEME == "ultron" else STATES
        spin_t, bright_t, frag_t, col_t = palette.get(state, palette["idle"])
        k = min(1.0, dt * 3.0)  # ease towards the target look
        self.cur[0] += (spin_t - self.cur[0]) * k
        self.cur[1] += (bright_t - self.cur[1]) * k
        self.cur[2] += (frag_t - self.cur[2]) * k
        self.cur[3] = [c + (t - c) * k for c, t in zip(self.cur[3], col_t)]
        spin, bright, fspeed, col = self.cur
        self.level += ((level if state == "listening" else 0.0) - self.level) * min(1.0, dt * 12)
        self.phase += spin * dt
        self.frag_phase += fspeed * dt
        t = now

        S = self.S
        c = S / 2
        img = Image.new("RGB", (S, S), (0, 0, 0))
        d = ImageDraw.Draw(img)

        speak = 0.5 + 0.5 * math.sin(t * 9.0) * math.sin(t * 3.3) if state == "speaking" else 0.0
        breathe = 1 + 0.02 * math.sin(t * 1.6)
        swell = 1 + 0.16 * self.level + 0.05 * speak
        R = S * 0.30 * swell * breathe

        def colour(b: float, white: float = 0.0):
            b = max(0.0, min(1.4, b * bright))
            return tuple(int(min(255, (ch + (255 - ch) * white) * b)) for ch in col)

        # --- 3D particle sphere ---
        ay, ax = self.phase, 0.42 + 0.08 * math.sin(t * 0.3)
        cy, sy, cx, sx = math.cos(ay), math.sin(ay), math.cos(ax), math.sin(ax)
        p = self.pts
        x = p[:, 0] * cy + p[:, 2] * sy
        z = -p[:, 0] * sy + p[:, 2] * cy
        y = p[:, 1] * cx - z * sx
        z = p[:, 1] * sx + z * cx
        depth = (z + 1) / 2  # 0 back .. 1 front
        tw = 0.75 + 0.25 * np.sin(t * 2.2 + self.p_twinkle)
        lum = (0.18 + 0.82 * depth ** 1.6) * tw
        px, py = c + x * R, c + y * R
        sizes = self.p_size * (0.55 + 0.6 * depth) * (1 + 0.5 * self.level)
        for j in (np.argsort(z) if self.grain else ()):
            r_ = sizes[j]
            if r_ < 0.9:
                d.point((px[j], py[j]), fill=colour(lum[j]))
            else:
                d.ellipse((px[j] - r_, py[j] - r_, px[j] + r_, py[j] + r_), fill=colour(lum[j], 0.12 * depth[j]))

        # --- tilted orbit rings (drawn in chunks, brighter in front) ---
        u = self.orbit_u
        for inc, node, rad, direction in self.orbits:
            ox, oy, oz = self._circle(u, rad, inc, node + direction * self.phase * 0.6)
            sx_, sy_ = c + ox * R, c + oy * R
            for a in range(0, len(u) - 1, 8):
                seg = [(sx_[b], sy_[b]) for b in range(a, min(a + 9, len(u)))]
                d.line(seg, fill=colour(0.12 + 0.5 * (oz[a + 4 if a + 4 < len(u) else a] / rad + 1) / 2), width=1)

        # --- comet swirls ---
        for rad, node, inc, speed, off in self.comets:
            head = off + t * speed * (0.6 + 0.4 * spin)
            sign = 1 if speed > 0 else -1
            tail = head - sign * np.linspace(0, 2.4, 40)
            ox, oy, oz = self._circle(tail, rad, inc, node + self.phase * 0.3)
            sx_, sy_ = c + ox * R, c + oy * R
            for a in range(len(tail) - 1, 0, -1):
                f = 1 - a / len(tail)
                d.line((sx_[a], sy_[a], sx_[a - 1], sy_[a - 1]), fill=colour(1.15 * f ** 1.5, 0.3 * f),
                       width=max(1, int(1 + 4 * f ** 2)))

        # --- segmented dial rings + ticks ---
        for r, w, segs, sp in self.rings:
            rr = S * r * (1 + 0.04 * self.level) * breathe
            rot = math.degrees(self.frag_phase * sp)
            box = (c - rr, c - rr, c + rr, c + rr)
            for start, ext in segs:
                d.arc(box, start + rot, start + rot + ext, fill=colour(0.85), width=w)
        rt = S * 0.488 * breathe
        rot = self.frag_phase * 0.05
        for a in range(0, 360, 4):
            ang = math.radians(a) + rot
            long = a % 30 == 0
            r1 = rt - (9 if long else 4)
            d.line((c + math.cos(ang) * r1, c + math.sin(ang) * r1, c + math.cos(ang) * rt, c + math.sin(ang) * rt),
                   fill=colour(0.9 if long else 0.45), width=2 if long else 1)

        # --- data fragments ---
        for r, a0, ext, w, sp, b in (self.frag if self.grain else ()):
            rr = S * r * breathe
            a = a0 + math.degrees(self.frag_phase * sp * 0.6)
            flick = 0.7 + 0.3 * math.sin(t * 3 + a0)
            d.arc((c - rr, c - rr, c + rr, c + rr), a, a + ext, fill=colour(b * flick), width=int(w))
        for r, a0, bw, bh, sp, b in (self.blocks if self.grain else ()):
            rr = S * r * swell ** 0.5 * breathe
            a = a0 + self.frag_phase * sp * 0.3
            bx, by = c + math.cos(a) * rr, c + math.sin(a) * rr
            d.rectangle((bx - bw / 2, by - bh / 2, bx + bw / 2, by + bh / 2), fill=colour(b * 0.8, 0.1))

        # --- scanner sweep while thinking/working ---
        if state in ("thinking", "working"):
            ang = (t * (2.4 if state == "working" else 1.6)) % (2 * math.pi)
            for k2 in range(14):
                a = ang - k2 * 0.035
                d.line((c + math.cos(a) * S * 0.12 * breathe, c + math.sin(a) * S * 0.12 * breathe,
                        c + math.cos(a) * S * 0.47 * breathe, c + math.sin(a) * S * 0.47 * breathe),
                       fill=colour(0.9 * (1 - k2 / 14)), width=2)

        # --- core: a hot gyroscope of rings around a small bright centre ---
        pulse = 0.5 + 0.5 * math.sin(t * (4 if state != "idle" else 1.6))
        core = S * (0.026 + 0.006 * pulse + 0.02 * self.level + 0.012 * speak) * breathe
        for rr, w, ext, sp in ((0.105, 2, 250, 1.0), (0.075, 3, 300, -1.6), (0.052, 2, 330, 2.3)):
            rr *= S * swell * breathe
            a = math.degrees(self.frag_phase * sp)
            d.arc((c - rr, c - rr, c + rr, c + rr), a, a + ext, fill=colour(1.0, 0.15), width=w)
        d.ellipse((c - core * 1.7, c - core * 1.7, c + core * 1.7, c + core * 1.7), fill=colour(0.45))
        d.ellipse((c - core, c - core, c + core, c + core), fill=colour(1.1, 0.5))
        d.ellipse((c - core * 0.45, c - core * 0.45, c + core * 0.45, c + core * 0.45), fill=colour(1.3, 0.9))

        # --- bloom ---
        small = img.resize((S // 3, S // 3), Image.BILINEAR)
        glow_wide = small.filter(ImageFilter.GaussianBlur(5)).resize((S, S), Image.BILINEAR)
        if not self.grain:  # the page orb is big: one wide glow pass keeps the frame light
            out = ImageChops.screen(img, glow_wide)
            out = ImageChops.screen(out, glow_wide)
            return ImageChops.add(out, Image.new("RGB", (S, S), bg))
        glow_tight = img.resize((S // 2, S // 2), Image.BILINEAR).filter(ImageFilter.GaussianBlur(1.5)).resize(
            (S, S), Image.BILINEAR)
        out = ImageChops.screen(img, glow_tight)
        if transparent:
            # Floating over the desktop: pure black is see-through, so drop the dim haze (it would look like a
            # dark smudge on light wallpapers) and keep only the bright hologram.
            out = ImageChops.screen(out, glow_tight)
            mask = out.convert("L").point(lambda v: 255 if v >= 34 else 0)
            return Image.composite(out, Image.new("RGB", (S, S), (0, 0, 0)), mask)
        out = ImageChops.screen(out, glow_wide)
        out = ImageChops.screen(out, glow_wide)
        return ImageChops.add(out, Image.new("RGB", (S, S), bg))
