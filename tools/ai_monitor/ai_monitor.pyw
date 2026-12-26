"""AI Monitor — a tiny always-on-top window for a local LLM workstation (Windows).

Shows CPU load and RAM, NVIDIA GPU load / VRAM / temperature, the model loaded in Ollama (size and
GPU share), and the token traffic and speed read from Ollama's own server.log.

Standalone: Python standard library only (tkinter, ctypes, urllib) + nvidia-smi from the NVIDIA driver.
Independent from STRADA — it watches the machine and Ollama, whatever the client.

Window: drag to move · right-click for the menu (reset counters, quit) · Esc quits.
"""
import ctypes
import json
import os
import re
import subprocess
import time
import tkinter as tk
import urllib.request
from ctypes import wintypes

REFRESH_MS = 1000
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA_URL.startswith("http"):
    OLLAMA_URL = "http://" + OLLAMA_URL
OLLAMA_LOG = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Ollama", "server.log")
SPEED_WINDOW_S = 60          # speeds are averaged over the last minute of calls

# ── Machine ──────────────────────────────────────────────────────────────────


class _FileTime(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def _ft(f):
    return (f.hi << 32) | f.lo


class Cpu:
    def __init__(self):
        self.prev = self._times()

    @staticmethod
    def _times():
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        return _ft(idle), _ft(kernel) + _ft(user)          # kernel time includes idle time

    def percent(self):
        idle, total = self._times()
        d_idle, d_total = idle - self.prev[0], total - self.prev[1]
        self.prev = (idle, total)
        return 0.0 if d_total <= 0 else max(0.0, min(100.0, 100.0 * (1 - d_idle / d_total)))


def ram_gb():
    m = _MemStatus()
    m.dwLength = ctypes.sizeof(_MemStatus)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return (m.ullTotalPhys - m.ullAvailPhys) / 1024 ** 3, m.ullTotalPhys / 1024 ** 3


_GPU_FIELDS = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
_THROTTLE_FIELDS = ["clocks_event_reasons.active", "clocks_throttle_reasons.active", None]   # newest driver first
# Reasons that mean "slowed down": SW power cap, HW slowdown, SW / HW thermal, power brake (not idle / app clocks)
_THROTTLE_MASK = {0x2: "power cap", 0x8: "HW slowdown", 0x20: "thermal", 0x40: "HW thermal", 0x80: "power brake"}


def _smi(fields):
    out = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=3,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.stdout.strip().splitlines() if out.returncode == 0 else None


def gpu():
    """[(name, util %, vram used MiB, vram total MiB, temp °C, [throttle reasons])], [] if unavailable."""
    while True:
        extra = _THROTTLE_FIELDS[0]
        try:
            lines = _smi(_GPU_FIELDS + ("," + extra if extra else ""))
        except Exception:
            return []
        if lines is not None or extra is None:
            break
        _THROTTLE_FIELDS.pop(0)                 # this driver does not know the field: try the older name
    rows = []
    for line in lines or []:
        parts = [p.strip() for p in line.split(",")]
        try:
            reasons = []
            if len(parts) == 6:
                mask = int(parts[5], 16)
                reasons = [label for bit, label in _THROTTLE_MASK.items() if mask & bit]
            rows.append((parts[0], float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]), reasons))
        except (ValueError, IndexError):
            pass
    return rows


# ── Ollama ───────────────────────────────────────────────────────────────────


def ollama_models():
    """[(name, size GB, share on GPU %, context, seconds before unload)]; None when Ollama does not answer."""
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/ps", timeout=1.5) as r:
            data = json.load(r)
    except Exception:
        return None
    out = []
    for m in data.get("models", []):
        size = m.get("size") or 0
        vram = m.get("size_vram") or 0
        out.append((m.get("name", "?"), size / 1024 ** 3, 100.0 * vram / size if size else 0.0,
                    m.get("context_length"), _seconds_left(m.get("expires_at"))))
    return out


def _seconds_left(iso):
    if not iso:
        return None
    try:
        from datetime import datetime
        iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)            # Go prints nanoseconds
        return (datetime.fromisoformat(iso.replace("Z", "+00:00")) - datetime.now().astimezone()).total_seconds()
    except Exception:
        return None


_TIMING = re.compile(r"(prompt eval|eval) time =\s*([\d.]+) ms /\s*(\d+) tokens")
_NEW_PROMPT = re.compile(r"task\.n_tokens = (\d+)")
_LAYERS = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
_FLASH = re.compile(r"flash_attn\s*=\s*(\w+)")
_KV = re.compile(r"llama_kv_cache: size =.*?\(\s*(\d+) cells.*?K \((\w+)\)")
_TRUNCATED = re.compile(r"truncated = 1\b")
_SHIFT = re.compile(r"(?<!-)context[ _]shift(?!\s*-)", re.I)
_GIN = re.compile(r"\[GIN\].*?\|\s*(\d{3})\s*\|\s*([\dhmsµun.]+)\s*\|.*?\"(/api/(?:chat|generate))\"")


def _gin_seconds(txt):
    total = 0.0
    for num, unit in re.findall(r"([\d.]+)(h|ms|µs|us|ns|m|s)", txt):
        total += float(num) * {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "µs": 1e-6, "us": 1e-6, "ns": 1e-9}[unit]
    return total


class OllamaLog:
    """Follows server.log from the moment the monitor starts: llama-server timings, the runtime set-up of the
    loaded model, and the warning signs (truncated prompts, context shifts, server errors)."""

    def __init__(self, path):
        self.path = path
        self.runtime = {}               # layers, flash attention, ctx cells, KV type of the last load
        self.pos = 0
        self._scan_last_load()
        self.reset()

    def reset(self):
        self.calls = 0
        self.prompt_tokens = 0          # prompt tokens received (cache hits included)
        self.computed_tokens = 0        # prompt tokens actually evaluated (cache misses)
        self.output_tokens = 0
        self.events = []                # (time, kind, tokens, ms) for the rolling speeds
        self.durations = []             # seconds per /api/chat call (last 50)
        self.truncated = self.shifts = self.errors = 0

    def _scan_last_load(self):
        """Read the existing log once for the runtime of the model loaded before the monitor started."""
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
            self.pos = fh.tell()
        for line in text.splitlines():
            self._runtime_line(line)

    def _runtime_line(self, line):
        for key, rx in (("layers", _LAYERS), ("flash", _FLASH), ("kv", _KV)):
            m = rx.search(line)
            if m:
                self.runtime[key] = m.groups()
                return True
        return False

    def feed(self, line, now=None):
        now = now or time.time()
        if self._runtime_line(line):
            return
        m = _NEW_PROMPT.search(line)
        if m:
            self.prompt_tokens += int(m.group(1))
            return
        m = _TIMING.search(line)
        if m:
            kind, ms, n = m.group(1), float(m.group(2)), int(m.group(3))
            if kind == "prompt eval":
                self.computed_tokens += n
            else:
                self.output_tokens += n
                self.calls += 1
            # llama.cpp times generation from the 2nd token (the 1st comes out of the prompt pass)
            self.events.append((now, kind, n if kind == "prompt eval" else max(n - 1, 0), ms))
            return
        m = _GIN.search(line)
        if m:
            if m.group(1).startswith("5"):
                self.errors += 1
            else:
                self.durations = (self.durations + [_gin_seconds(m.group(2))])[-50:]
            return
        if _TRUNCATED.search(line):
            self.truncated += 1
        elif "--context-shift" not in line and _SHIFT.search(line):
            self.shifts += 1

    def cache_rate(self):
        return None if not self.prompt_tokens else max(0.0, 100.0 * (1 - self.computed_tokens / self.prompt_tokens))

    def alerts(self):
        out = []
        if self.truncated:
            out.append(f"{self.truncated} truncated")
        if self.shifts:
            out.append(f"{self.shifts} ctx shift")
        if self.errors:
            out.append(f"{self.errors} err 5xx")
        return out

    def poll(self):
        if not os.path.exists(self.path):
            return
        size = os.path.getsize(self.path)
        if size < self.pos:             # Ollama restarted: a new log
            self.pos = 0
        if size == self.pos:
            return
        with open(self.path, "r", encoding="utf-8", errors="ignore") as fh:
            fh.seek(self.pos)
            chunk = fh.read()
            self.pos = fh.tell()
        for line in chunk.splitlines():
            self.feed(line)

    def speeds(self, now=None):
        """(prompt tok/s, generation tok/s) over the last SPEED_WINDOW_S seconds of calls."""
        now = now or time.time()
        self.events = [e for e in self.events if now - e[0] <= SPEED_WINDOW_S]
        res = []
        for kind in ("prompt eval", "eval"):
            n = sum(e[2] for e in self.events if e[1] == kind)
            ms = sum(e[3] for e in self.events if e[1] == kind)
            res.append(n * 1000.0 / ms if ms > 0 else None)
        return tuple(res)


# ── Window ───────────────────────────────────────────────────────────────────

BG, FG, DIM, BAR_BG = "#1a1c2e", "#e8e8f0", "#8a8ca8", "#2c2f48"
OK, WARN, HOT = "#5B4FD3", "#d9a21b", "#d9534f"
W, ROW = 300, 20


def _k(n):
    return f"{n / 1e6:.2f} M" if n >= 1e6 else f"{n / 1e3:.1f} k" if n >= 1e3 else str(int(n))


class App:
    def __init__(self, root):
        self.root, self.cpu, self.log = root, Cpu(), OllamaLog(OLLAMA_LOG)
        self.started = time.time()
        root.title("AI Monitor")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.93)
        root.configure(bg=BG)
        self.canvas = tk.Canvas(root, width=W, height=ROW * 11 + 8, bg=BG, highlightthickness=0)
        self.canvas.pack()
        x0 = root.winfo_screenwidth() - W - 16
        root.geometry(f"+{x0}+16")
        for seq, fn in (("<ButtonPress-1>", self._grab), ("<B1-Motion>", self._drag)):
            self.canvas.bind(seq, fn)
        menu = tk.Menu(root, tearoff=0)
        menu.add_command(label="Reset token counters", command=self._reset)
        menu.add_command(label="Toggle always on top", command=self._toggle_top)
        menu.add_separator()
        menu.add_command(label="Quit", command=root.destroy)
        self.canvas.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
        root.bind("<Escape>", lambda e: root.destroy())
        self.tick()

    def _grab(self, e):
        self._dx, self._dy = e.x, e.y

    def _drag(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _reset(self):
        self.log.reset()
        self.started = time.time()

    def _toggle_top(self):
        self.root.attributes("-topmost", not self.root.attributes("-topmost"))

    def _row(self, i, label, value, pct=None):
        y = 6 + i * ROW
        c = self.canvas
        c.create_text(8, y + 8, text=label, fill=DIM, anchor="w", font=("Segoe UI", 8))
        if pct is not None:
            c.create_rectangle(62, y + 3, 152, y + 13, fill=BAR_BG, width=0)
            colour = HOT if pct >= 90 else WARN if pct >= 70 else OK
            c.create_rectangle(62, y + 3, 62 + 90 * max(0, min(pct, 100)) / 100, y + 13, fill=colour, width=0)
        c.create_text(W - 8, y + 8, text=value, fill=FG, anchor="e", font=("Consolas", 9))

    def tick(self):
        try:
            self.draw()
        finally:
            self.root.after(REFRESH_MS, self.tick)

    def draw(self):
        self.log.poll()
        self.canvas.delete("all")
        cpu = self.cpu.percent()
        used, total = ram_gb()
        self._row(0, "CPU", f"{cpu:4.0f} %", cpu)
        self._row(1, "RAM", f"{used:4.1f}/{total:.0f} GB", 100 * used / total)
        throttle = self._draw_gpu()
        self._draw_model()
        self._draw_traffic()
        alerts = self.log.alerts() + throttle
        y = 6 + 10 * ROW
        self.canvas.create_text(8, y + 8, text="Alerts", fill=DIM, anchor="w", font=("Segoe UI", 8))
        self.canvas.create_text(W - 8, y + 8, text=" · ".join(alerts) if alerts else "none",
                                fill=HOT if alerts else "#4caf7a", anchor="e", font=("Consolas", 9))

    def _draw_gpu(self):
        gpus = gpu()
        if not gpus:
            self._row(2, "GPU", "nvidia-smi ?")
            self._row(3, "VRAM", "—")
            return []
        name, util, vu, vt, temp, reasons = gpus[-1]           # the discrete card is listed last if several
        self._row(2, "GPU", f"{util:4.0f} %  {temp:.0f}°C", util)
        self._row(3, "VRAM", f"{vu / 1024:4.1f}/{vt / 1024:.1f} GB", 100 * vu / vt if vt else 0)
        return [f"GPU {r}" for r in reasons if util > 5]       # an idle card lowering its clocks is normal

    def _draw_model(self):
        models = ollama_models()
        rt = self.log.runtime
        if not models:
            self._row(4, "Model", "Ollama not running" if models is None else "none loaded")
            self._row(5, "On GPU", "—")
        else:
            name, size, share, ctx, left = models[0]
            self._row(4, "Model", f"{name.split(':')[0][:18]}  {size:.1f} GB")
            layers = "/".join(rt["layers"]) + " L" if "layers" in rt else ""
            unload = f" · {int(left // 60)}:{int(left % 60):02d}" if left is not None and left > 0 else ""
            self._row(5, "On GPU", f"{share:3.0f} % {layers}{unload}", share)
        parts = []
        if "kv" in rt:
            parts.append(f"ctx {int(rt['kv'][0]) // 1024}k {rt['kv'][1]}")
        if "flash" in rt:
            parts.append("FA " + ("on" if rt["flash"][0].lower() in ("enabled", "on", "1", "true") else "off"))
        self._row(6, "Runtime", " · ".join(parts) if parts else "—")

    def _draw_traffic(self):
        lg = self.log
        p, g = lg.speeds()
        self._row(7, "Speed", f"in {p:4.0f} · out {g:4.1f} t/s" if p or g else "idle")
        last = f"{lg.durations[-1]:.1f} s (avg {sum(lg.durations) / len(lg.durations):.1f})" if lg.durations else "—"
        cache = lg.cache_rate()
        self._row(8, "Last call", last + (f" · cache {cache:.0f} %" if cache is not None else ""))
        self._row(9, "Tokens", f"{_k(lg.prompt_tokens)} in ({_k(lg.computed_tokens)} new) · "
                               f"{_k(lg.output_tokens)} out · {lg.calls}")


def _single_instance():
    """A second launch (e.g. STRADA restarted) exits quietly: the port stays bound while the monitor runs."""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 47913))
    except OSError:
        return None
    return sock


def main():
    lock = _single_instance()
    if lock is None:
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
