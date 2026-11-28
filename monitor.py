"""Proactive alerts: JARVIS watches the laptop and speaks up on its own.

It only *tells* you things (battery, overheating CPU, memory, disk, internet). It never takes an action by
itself — if you want something done about it, just say so.
"""
from __future__ import annotations

import datetime as _dt
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import psutil

import settings
from settings import env, log

BATTERY_LOW = int(env("JARVIS_BATTERY_LOW", "20"))
BATTERY_CRITICAL = int(env("JARVIS_BATTERY_CRITICAL", "10"))


def _quiet_hours() -> tuple[int, int] | None:
    """JARVIS_QUIET_HOURS=23-7 -> alerts are shown but not spoken between 23:00 and 07:00 (critical ones still are)."""
    raw = env("JARVIS_QUIET_HOURS")
    try:
        a, b = (int(x) for x in raw.split("-"))
        return a % 24, b % 24
    except ValueError:
        return None


def in_quiet_hours(now: _dt.datetime | None = None) -> bool:
    qh = _quiet_hours()
    if not qh:
        return False
    h = (now or _dt.datetime.now()).hour
    a, b = qh
    return a <= h < b if a < b else (h >= a or h < b)


class Monitor:
    def __init__(self, alert: Callable[[str, bool], None], probe_host: str = "",
                 on_network: Callable[[bool], str | None] | None = None):
        """alert(message, critical). on_network(online) is told when the connection drops or comes back, and may
        return a sentence to add to the spoken alert."""
        self.alert = alert
        self.on_network = on_network
        self.probe = urlparse(probe_host).hostname or "generativelanguage.googleapis.com"
        self._stop = threading.Event()
        self.last: dict[str, float] = {}        # alert key -> time last said
        self.flags: set[str] = set()            # one-shot alerts already given this cycle
        self.cpu_high = 0
        self.ram_high = 0
        self.net_fail = 0
        self.online = True
        psutil.cpu_percent(interval=None)       # prime the CPU counter

    def start(self):
        threading.Thread(target=self._loop, name="monitor", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _say(self, key: str, message: str, cooldown_s: float, critical: bool = False):
        now = time.time()
        if now - self.last.get(key, 0) < cooldown_s:
            return
        self.last[key] = now
        if settings.ADDRESS:  # "Sir, battery is down to 20 percent."
            message = f"{settings.ADDRESS[0].upper()}{settings.ADDRESS[1:]}, {message[0].lower()}{message[1:]}"
        log.info("alert %s: %s", key, message)
        self.alert(message, critical)

    def _loop(self):
        tick = 0
        while not self._stop.wait(30 if tick else 20):
            tick += 1
            for check in (self.check_battery, self.check_cpu, self.check_ram):
                try:
                    check()
                except Exception:
                    log.exception("monitor check failed")
            if tick % 2 == 0 or not self.online:  # every minute; every 30 s while offline
                try:
                    self.check_network()
                except Exception:
                    log.exception("network check failed")
            if tick % 20 == 1:
                try:
                    self.check_disk()
                except Exception:
                    log.exception("disk check failed")

    # ---------- checks ----------
    def check_battery(self):
        b = psutil.sensors_battery()
        if b is None:
            return
        pct = round(b.percent)
        if b.power_plugged:
            self.flags -= {"bat_low", "bat_critical"}
            if pct < 98:
                self.flags.add("charging")  # only announce "full" after actually watching it charge
            if pct >= 100 and "charging" in self.flags and "bat_full" not in self.flags:
                self.flags.add("bat_full")
                self._say("bat_full", "The battery is fully charged. You can unplug the charger if you like.", 3600)
            return
        self.flags -= {"bat_full", "charging"}
        mins =f" About {b.secsleft // 60} minutes left." if b.secsleft and b.secsleft > 0 and b.secsleft != psutil.POWER_TIME_UNLIMITED else ""
        if pct <= BATTERY_CRITICAL and "bat_critical" not in self.flags:
            self.flags |= {"bat_critical", "bat_low"}
            self._say("bat_critical", f"Battery is critically low at {pct} percent.{mins} Please plug in now.", 0, True)
        elif pct <= BATTERY_LOW and "bat_low" not in self.flags:
            self.flags.add("bat_low")
            self._say("bat_low", f"Battery is down to {pct} percent.{mins} You may want to plug in.", 0)

    def check_cpu(self):
        usage = psutil.cpu_percent(interval=None)
        self.cpu_high = self.cpu_high + 1 if usage >= 90 else 0
        if self.cpu_high >= 4:  # ~2 minutes flat out
            top = _top_process("cpu")
            who = f", mostly {top}" if top else ""
            self._say("cpu", f"The processor has been running near full load for a couple of minutes{who}. "
                             "That can make the laptop hot and slow.", 30 * 60)

    def check_ram(self):
        vm = psutil.virtual_memory()
        self.ram_high = self.ram_high + 1 if vm.percent >= 92 else 0
        if self.ram_high >= 2:
            top = _top_process("memory")
            who = f" {top} is using the most." if top else ""
            self._say("ram", f"Memory is almost full at {vm.percent:.0f} percent.{who}", 30 * 60)

    def check_disk(self):
        anchor = Path.home().anchor or "C:\\"
        du = shutil.disk_usage(anchor)
        free_gb = du.free / 2**30
        if free_gb < 5 or du.free / du.total < 0.05:
            self._say("disk", f"Drive {anchor[:2]} is nearly full: only {free_gb:.1f} gigabytes free.", 6 * 3600)

    def check_network(self):
        ok = _reachable(self.probe)
        if ok:
            if not self.online:
                self.online = True
                extra = self._network_changed(True)
                self._say("net_up", "We're back online." + (f" {extra}" if extra else ""), 60)
            self.net_fail = 0
            return
        self.net_fail += 1
        if self.online and self.net_fail >= 2:
            self.online = False
            extra = self._network_changed(False)
            self._say("net_down", "Heads up, the internet connection just dropped. " + (
                extra or "I can still control the laptop, but I can't think very well without it."), 60)

    def _network_changed(self, online: bool) -> str | None:
        try:
            return self.on_network(online) if self.on_network else None
        except Exception:
            log.exception("network change handler failed")
            return None


def _reachable(host: str) -> bool:
    try:
        with socket.create_connection((host, 443), timeout=4):
            return True
    except OSError:
        return False


def _top_process(kind: str) -> str:
    try:
        procs = list(psutil.process_iter(["name", "memory_info"]))
        if kind == "cpu":
            for p in procs:
                try:
                    p.cpu_percent(None)
                except psutil.Error:
                    pass
            time.sleep(1)
            scored = []
            for p in procs:
                try:
                    scored.append((p.cpu_percent(None), p.info["name"]))
                except psutil.Error:
                    pass
        else:
            scored = [(p.info["memory_info"].rss, p.info["name"]) for p in procs if p.info.get("memory_info")]
        scored = [s for s in scored if s[1] and s[1].lower() not in ("system idle process", "system", "idle")]
        return max(scored)[1].removesuffix(".exe") if scored else ""
    except Exception:
        return ""
