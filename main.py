import ctypes
import json
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QThread, QTimer, Signal, Slot, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout,
    QWidget, QListWidget, QListWidgetItem, QInputDialog,
    QHeaderView, QScrollArea, QTableWidget, QTableWidgetItem
)

APP_NAME = "ClickPilot"
APP_DIR = Path.home() / ".clickpilot"
APP_DIR.mkdir(exist_ok=True)
SETTINGS_FILE = APP_DIR / "settings.json"
PROFILES_FILE = APP_DIR / "profiles.json"
MACROS_FILE = APP_DIR / "macros.json"

try:
    from pynput.mouse import Button, Controller as MouseController, Listener as MouseListener
    from pynput.keyboard import (GlobalHotKeys, HotKey, Key, KeyCode,
                                 Controller as KeyController, Listener as KeyListener)
    PYNPUT_OK = True
except Exception:
    PYNPUT_OK = False


CLICK_TYPES = {
    "Single click": 1,
    "Double click": 2,
    "Triple click": 3,
    "5 clicks": 5,
    "10 clicks": 10,
}

DEFAULTS = {
    "interval_ms": 100,
    "button": "Left",
    "click_type": "Single click",
    "mode": "Current cursor",
    "x": 500,
    "y": 400,
    "repeat_count": 100,
    "unlimited": True,
    "delay_ms": 0,
    "hotkey": "<f6>",
    "point_hotkey": "<f7>",
    "record_hotkey": "<f10>",
    "mark_hotkey": "<f9>",
    "play_hotkey": "<f8>",
    "macro_record_mouse": True,
    "macro_record_keys": True,
    "macro_speed": 1.0,
    "macro_loop": False,
    "macro_repeat": 1,
    "macro_pause_ms": 0,
    "macro_delay_ms": 0,
    "trigger_type": "Keyboard key",
    "trigger_mouse": "Side button 1 (back)",
    "trigger_mode": "Press to start / stop",
    "theme": "Dark",
    "always_on_top": False,
    "protect_window": True,
    "minimize_on_start": False,
}

TRIGGER_TYPES = ["Keyboard key", "Mouse button"]
TRIGGER_MOUSE = {
    "Middle button": "middle",
    "Side button 1 (back)": "x1",
    "Side button 2 (forward)": "x2",
}
TRIGGER_MOUSE_SHORT = {"Middle button": "Middle", "Side button 1 (back)": "Side 1",
                       "Side button 2 (forward)": "Side 2"}
TRIGGER_MODES = ["Press to start / stop", "Hold to click"]

# Keys that belong to a profile (the rest are app-wide settings).
PROFILE_KEYS = [
    "interval_ms", "button", "click_type", "mode", "x", "y",
    "repeat_count", "unlimited", "delay_ms", "hotkey",
]


def resource_path(relative):
    base = getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent
    return Path(base) / relative


SPECIAL_KEYS = {
    "ctrl", "alt", "shift", "cmd", "esc", "space", "enter", "tab", "backspace",
    "delete", "home", "end", "insert", "page_up", "page_down", "up", "down",
    "left", "right", "pause", "scroll_lock", "caps_lock", "num_lock",
    "print_screen", "menu",
} | {f"f{i}" for i in range(1, 21)}

KEY_ALIASES = {
    "control": "ctrl", "strg": "ctrl", "escape": "esc", "return": "enter",
    "del": "delete", "entf": "delete", "pgup": "page_up", "pgdn": "page_down",
    "win": "cmd", "windows": "cmd", "super": "cmd",
}


def normalize_hotkey(text):
    """'F6' -> '<f6>', 'Ctrl+Shift+S' -> '<ctrl>+<shift>+s'. Raises ValueError if invalid."""
    parts = [p.strip().strip("<>").lower() for p in text.replace(" ", "").split("+")]
    parts = [KEY_ALIASES.get(p, p) for p in parts if p]
    if not parts:
        return "<f6>"
    out = []
    for p in parts:
        if p in SPECIAL_KEYS:
            out.append(f"<{p}>")
        elif len(p) == 1:
            out.append(p)
        else:
            raise ValueError(f"Unknown key: {p}")
    result = "+".join(out)
    if PYNPUT_OK:
        HotKey.parse(result)  # raises ValueError if pynput cannot use it
    return result


def pretty_hotkey(value):
    return str(value).replace("<", "").replace(">", "").upper()


def set_timer_resolution(enable):
    """Windows: request 1 ms timer resolution so short intervals are accurate."""
    if sys.platform != "win32":
        return
    try:
        winmm = ctypes.windll.winmm
        (winmm.timeBeginPeriod if enable else winmm.timeEndPeriod)(1)
    except Exception:
        pass


class ClickWorker(QThread):
    status = Signal(str)
    count_changed = Signal(int)
    finished_reason = Signal(str)

    def __init__(self, config):
        super().__init__()
        self.config = config.copy()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.count = 0
        # (x, y, w, h) in screen pixels of the ClickPilot window. Clicks that would
        # land inside it are skipped, so the app can never click its own buttons.
        self.guard_rect = None

    def stop(self):
        self.stop_event.set()
        self.pause_event.set()

    def toggle_pause(self):
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.status.emit("Paused")
        else:
            self.pause_event.set()
            self.status.emit("Running")

    def over_guard(self, pos):
        r = self.guard_rect
        if not r:
            return False
        return r[0] <= pos[0] < r[0] + r[2] and r[1] <= pos[1] < r[1] + r[3]

    def wait_until(self, deadline):
        """Sleep until `deadline` (perf_counter time). Sleeps for long waits and
        spins for the last ~3 ms, which is what makes 1 ms intervals accurate."""
        while not self.stop_event.is_set():
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return
            if remaining > 0.003:
                self.stop_event.wait(remaining - 0.002)
            else:
                time.sleep(0)

    def run(self):
        if not PYNPUT_OK:
            self.finished_reason.emit("Missing dependency: pynput")
            return
        set_timer_resolution(True)
        try:
            self.click_loop()
        except Exception as exc:
            self.finished_reason.emit(f"Error: {exc}")
        finally:
            set_timer_resolution(False)

    def click_loop(self):
        cfg = self.config
        mouse = MouseController()
        button = {
            "Left": Button.left,
            "Right": Button.right,
            "Middle": Button.middle,
        }.get(cfg["button"], Button.left)
        interval = max(0.0, min(60.0, float(cfg["interval_ms"]) / 1000.0))
        burst = max(1, int(cfg.get("burst", 1)))
        limit = 0 if cfg.get("unlimited", True) else max(1, int(cfg["repeat_count"]))
        fixed = cfg["mode"] == "Fixed position"
        target = (int(cfg["x"]), int(cfg["y"]))
        protect = bool(cfg.get("protect_window", True))
        delay = max(0, int(cfg.get("delay_ms", 0))) / 1000.0
        clock = time.perf_counter
        self.count = 0

        if delay:
            self.status.emit(f"Starting in {delay:g} s")
            if self.stop_event.wait(delay):
                self.finished_reason.emit("Stopped")
                return
        self.status.emit("Running")

        deadline = clock()
        last_emit = 0.0
        while not self.stop_event.is_set() and (limit == 0 or self.count < limit):
            if not self.pause_event.is_set():
                while not self.pause_event.wait(0.05):
                    if self.stop_event.is_set():
                        break
                deadline = clock()  # don't burst-click after a pause
                if self.stop_event.is_set():
                    break
            pos = target if fixed else mouse.position
            if protect and self.over_guard(pos):
                if interval < 0.01:
                    self.stop_event.wait(0.01)
            else:
                if fixed:
                    mouse.position = target
                n = burst if limit == 0 else min(burst, limit - self.count)
                mouse.click(button, n)
                self.count += n
                now = clock()
                if now - last_emit >= 0.05:  # don't flood the GUI at high speed
                    self.count_changed.emit(self.count)
                    last_emit = now
            if interval > 0:
                deadline += interval
                self.wait_until(deadline)
                now = clock()
                if now - deadline > interval:  # PC can't keep up: don't catch up in a burst
                    deadline = now
            else:
                time.sleep(0)  # max speed: yield so the GUI stays responsive
        self.count_changed.emit(self.count)
        self.finished_reason.emit("Stopped" if self.stop_event.is_set() else "Completed")


class HotkeyBridge(QObject):
    toggle_requested = Signal()
    point_requested = Signal()
    trigger_pressed = Signal()
    record_requested = Signal()
    mark_requested = Signal()
    play_requested = Signal()
    trigger_released = Signal()
    key_event = Signal(str, bool, float)


def key_token(key):
    """Serializable id of a pynput key, used to store and replay macros."""
    name = getattr(key, "name", None)
    if name:
        return f"special:{name}"
    vk = getattr(key, "vk", None)
    if sys.platform == "win32" and vk is not None:
        return f"vk:{vk}"
    char = getattr(key, "char", None)
    if char:
        return f"char:{char}"
    return f"vk:{vk}" if vk is not None else None


def token_to_key(token):
    kind, _, value = str(token).partition(":")
    if kind == "special":
        return getattr(Key, value, None)
    if kind == "vk":
        return KeyCode.from_vk(int(value))
    if kind == "char" and value:
        return value
    return None


def hotkey_tokens(hotkey):
    """Key tokens that belong to a hotkey string like '<ctrl>+<f9>', so they aren't recorded."""
    tokens = set()
    for part in str(hotkey).split("+"):
        part = part.strip()
        if not part:
            continue
        if part.startswith("<") and part.endswith(">"):
            name = part[1:-1]
            tokens.add(f"special:{name}")
            if name in ("ctrl", "alt", "shift", "cmd"):
                tokens |= {f"special:{name}_l", f"special:{name}_r"}
                if name == "alt":
                    tokens.add("special:alt_gr")
        else:
            tokens |= {f"char:{part}", f"char:{part.upper()}"}
            if len(part) == 1:
                tokens.add(f"vk:{ord(part.upper())}")
    return tokens


class MacroRecorder:
    """Collects mouse moves, clicks and key presses with timestamps. No Qt, easy to test.

    Event tuples:  (t, "move", x, y) | (t, "mouse", button, pressed, x, y) | (t, "key", token, pressed)
    """
    MOVE_MIN_DT = 0.008  # keep at most ~125 move samples per second

    def __init__(self, record_mouse=True, record_keys=True, ignore_pos=None, ignore_tokens=()):
        self.record_mouse = record_mouse
        self.record_keys = record_keys
        self.ignore_pos = ignore_pos
        self.ignore_tokens = set(ignore_tokens)
        self.events = []
        self.marks = []
        self.t0 = 0.0
        self.last_move = -1.0
        self.down_keys = set()
        self.down_buttons = {}

    def start(self, now):
        self.t0 = now

    def _ignored(self, x, y):
        return bool(self.ignore_pos and self.ignore_pos(x, y))

    def on_move(self, x, y, now):
        if not self.record_mouse or self._ignored(x, y):
            return
        t = now - self.t0
        if t - self.last_move < self.MOVE_MIN_DT:
            return
        self.last_move = t
        self.events.append((t, "move", int(x), int(y)))

    def on_click(self, x, y, button, pressed, now):
        if not self.record_mouse or self._ignored(x, y):
            return
        if pressed:
            self.down_buttons[button] = (int(x), int(y))
        elif self.down_buttons.pop(button, None) is None:
            return  # release of a click that started before recording
        self.events.append((now - self.t0, "mouse", button, bool(pressed), int(x), int(y)))

    def on_key(self, token, pressed, now):
        if not self.record_keys or token is None or token in self.ignore_tokens:
            return
        if pressed:
            if token in self.down_keys:
                return  # auto-repeat while held
            self.down_keys.add(token)
        else:
            if token not in self.down_keys:
                return
            self.down_keys.discard(token)
        self.events.append((now - self.t0, "key", token, bool(pressed)))

    def mark(self, x, y, now):
        """Marked click point: move there and click."""
        t = now - self.t0
        x, y = int(x), int(y)
        self.marks.append((x, y))
        self.events.append((t, "move", x, y))
        self.events.append((t + 0.001, "mouse", "left", True, x, y))
        self.events.append((t + 0.05, "mouse", "left", False, x, y))

    def finish(self, now):
        t = now - self.t0
        for token in sorted(self.down_keys):
            self.events.append((t, "key", token, False))
        for button, (x, y) in self.down_buttons.items():
            self.events.append((t, "mouse", button, False, x, y))
        self.down_keys.clear()
        self.down_buttons.clear()
        self.events.sort(key=lambda e: e[0])
        if self.events:  # trim the idle time before the first event
            first = self.events[0][0]
            self.events = [(e[0] - first,) + tuple(e[1:]) for e in self.events]
        return self.events


class MacroPlayer(QThread):
    status = Signal(str)
    progress = Signal(int, int)
    finished_reason = Signal(str)

    def __init__(self, events, config):
        super().__init__()
        self.events = [tuple(e) for e in events]
        self.config = config.copy()
        self.stop_event = threading.Event()
        self.guard_rect = None

    def stop(self):
        self.stop_event.set()

    def over_guard(self, pos):
        r = self.guard_rect
        if not r:
            return False
        return r[0] <= pos[0] < r[0] + r[2] and r[1] <= pos[1] < r[1] + r[3]

    def wait_until(self, deadline):
        while not self.stop_event.is_set():
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return
            if remaining > 0.003:
                self.stop_event.wait(remaining - 0.002)
            else:
                time.sleep(0)

    def run(self):
        if not PYNPUT_OK:
            self.finished_reason.emit("Missing dependency: pynput")
            return
        set_timer_resolution(True)
        mouse = MouseController()
        keyboard = KeyController()
        held_keys, held_buttons = [], []
        try:
            reason = self.play(mouse, keyboard, held_keys, held_buttons)
        except Exception as exc:
            reason = f"Error: {exc}"
        finally:
            for key in held_keys:  # never leave keys or buttons stuck down
                try:
                    keyboard.release(key)
                except Exception:
                    pass
            for button in held_buttons:
                try:
                    mouse.release(button)
                except Exception:
                    pass
            set_timer_resolution(False)
        self.finished_reason.emit(reason)

    def play(self, mouse, keyboard, held_keys, held_buttons):
        cfg = self.config
        if not self.events:
            return "Nothing recorded"
        speed = max(0.05, float(cfg.get("macro_speed", 1.0)))
        loops = 0 if cfg.get("macro_loop", False) else max(1, int(cfg.get("macro_repeat", 1)))
        pause = max(0, int(cfg.get("macro_pause_ms", 0))) / 1000.0
        delay = max(0, int(cfg.get("macro_delay_ms", 0))) / 1000.0
        protect = bool(cfg.get("protect_window", True))
        buttons = {n: getattr(Button, n) for n in ("left", "right", "middle", "x1", "x2") if hasattr(Button, n)}
        start_pos = None
        for e in self.events:
            if e[1] == "move":
                start_pos = (e[2], e[3])
                break
            if e[1] == "mouse":
                start_pos = (e[4], e[5])
                break

        if delay:
            self.status.emit(f"Starting in {delay:g} s")
            if self.stop_event.wait(delay):
                return "Stopped"
        self.status.emit("Playing")
        loop = 0
        while not self.stop_event.is_set() and (loops == 0 or loop < loops):
            loop += 1
            self.progress.emit(loop, loops)
            if start_pos:
                mouse.position = start_pos  # jump to the start point
            base = time.perf_counter()
            for ev in self.events:
                self.wait_until(base + ev[0] / speed)
                if self.stop_event.is_set():
                    break
                try:
                    self.do_event(ev, mouse, keyboard, buttons, held_keys, held_buttons, protect)
                except Exception:
                    pass  # one bad event must not abort the whole macro
            if self.stop_event.is_set():
                break
            if pause and (loops == 0 or loop < loops):
                if self.stop_event.wait(pause):
                    break
        return "Stopped" if self.stop_event.is_set() else "Completed"

    def do_event(self, ev, mouse, keyboard, buttons, held_keys, held_buttons, protect):
        kind = ev[1]
        if kind == "move":
            mouse.position = (ev[2], ev[3])
        elif kind == "mouse":
            name, pressed, x, y = ev[2], ev[3], ev[4], ev[5]
            if protect and self.over_guard((x, y)):
                return
            button = buttons.get(name, Button.left)
            mouse.position = (x, y)
            if pressed:
                mouse.press(button)
                held_buttons.append(button)
            else:
                mouse.release(button)
                if button in held_buttons:
                    held_buttons.remove(button)
        elif kind == "key":
            key = token_to_key(ev[2])
            if key is None:
                return
            if ev[3]:
                keyboard.press(key)
                held_keys.append(key)
            else:
                keyboard.release(key)
                if key in held_keys:
                    held_keys.remove(key)


VK_LABELS = {186: ";", 187: "=", 188: ",", 189: "-", 190: ".", 191: "/",
             192: "`", 219: "[", 220: "\\", 221: "]", 222: "'"}
KEY_LABELS = {
    "shift": "Shift", "shift_l": "Shift", "shift_r": "Shift",
    "ctrl": "Ctrl", "ctrl_l": "Ctrl", "ctrl_r": "Ctrl",
    "alt": "Alt", "alt_l": "Alt", "alt_r": "Alt", "alt_gr": "Alt",
    "cmd": "Win", "cmd_l": "Win", "cmd_r": "Win",
    "space": "Space", "enter": "Enter", "backspace": "Backspace", "tab": "Tab",
    "caps_lock": "Caps", "esc": "Esc", "delete": "Del", "insert": "Ins",
    "home": "Home", "end": "End", "page_up": "PgUp", "page_down": "PgDn",
    "up": "↑", "down": "↓", "left": "←", "right": "→",
    "print_screen": "PrtSc", "scroll_lock": "ScrLk", "pause": "Pause",
    "num_lock": "NumLk", "menu": "Menu",
}


def key_name(key):
    """Human-readable label for a pynput key (same label = same physical key)."""
    name = getattr(key, "name", None)
    if name:  # special keys (pynput.keyboard.Key)
        if name in KEY_LABELS:
            return KEY_LABELS[name]
        if name[0] == "f" and name[1:].isdigit():
            return name.upper()
        return name.replace("_", " ").title()
    vk = getattr(key, "vk", None)
    if sys.platform == "win32" and vk is not None:
        if 65 <= vk <= 90 or 48 <= vk <= 57:
            return chr(vk)
        if 96 <= vk <= 105:
            return f"Num{vk - 96}"
        if vk in VK_LABELS:
            return VK_LABELS[vk]
    char = getattr(key, "char", None)
    if char and char.isprintable():
        return char.upper()
    return f"Key {vk}" if vk is not None else "?"


def fmt_duration(seconds):
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.2f} s"


class KeyStats:
    """Tracks which keys are down and how long each key was held. No Qt, easy to test."""

    def __init__(self):
        self.down = {}
        self.stats = {}

    def press(self, name, t):
        if name in self.down:  # auto-repeat while held
            return False
        self.down[name] = t
        st = self.stats.setdefault(name, {"count": 0, "total": 0.0, "longest": 0.0, "last": 0.0})
        st["count"] += 1
        return True

    def release(self, name, t):
        start = self.down.pop(name, None)
        if start is None:
            return None
        duration = max(0.0, t - start)
        st = self.stats.setdefault(name, {"count": 0, "total": 0.0, "longest": 0.0, "last": 0.0})
        st["total"] += duration
        st["longest"] = max(st["longest"], duration)
        st["last"] = duration
        return duration

    def held(self, now):
        return [(n, now - t) for n, t in sorted(self.down.items(), key=lambda kv: kv[1])]

    def counts(self):
        return {n: st["count"] for n, st in self.stats.items()}

    def clear(self):
        self.down.clear()
        self.stats.clear()


KEYBOARD_ROWS = [
    [("Esc", 1), (None, 1)] + [(f"F{i}", 1) for i in range(1, 5)] + [(None, 0.5)]
    + [(f"F{i}", 1) for i in range(5, 9)] + [(None, 0.5)] + [(f"F{i}", 1) for i in range(9, 13)],
    [(k, 1) for k in "`1234567890-="] + [("Backspace", 2)],
    [("Tab", 1.5)] + [(k, 1) for k in "QWERTYUIOP[]"] + [("\\", 1.5)],
    [("Caps", 1.8)] + [(k, 1) for k in "ASDFGHJKL;'"] + [("Enter", 2.2)],
    [("Shift", 2.3)] + [(k, 1) for k in "ZXCVBNM,./"] + [("Shift", 2.7)],
    [("Ctrl", 1.4), ("Win", 1.2), ("Alt", 1.2), ("Space", 6.2), ("Alt", 1.2),
     ("Win", 1.2), ("Menu", 1.2), ("Ctrl", 1.4)],
]


class KeyboardWidget(QWidget):
    """On-screen keyboard: held keys light up green, often-used keys are tinted blue."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(230)
        self.pressed = set()
        self.counts = {}

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        unit = max(8.0, min((w - 12) / 15.0, (h - 12) / 6.3))
        ox = (w - unit * 15) / 2
        oy = (h - unit * 6.3) / 2
        max_count = max(self.counts.values()) if self.counts else 1
        font = painter.font()
        font.setPointSizeF(max(6.0, unit * 0.2))
        painter.setFont(font)
        gap = unit * 0.07
        for r, row in enumerate(KEYBOARD_ROWS):
            x = ox
            y = oy + r * unit + (unit * 0.3 if r > 0 else 0)
            for label, width in row:
                if label is None:
                    x += width * unit
                    continue
                rect = QRectF(x + gap, y + gap, width * unit - 2 * gap, unit - 2 * gap)
                count = self.counts.get(label, 0)
                if label in self.pressed:
                    brush, text = QColor(102, 214, 167), QColor(8, 40, 28)
                elif count:
                    alpha = 50 + int(170 * count / max_count)
                    brush, text = QColor(124, 156, 255, alpha), QColor(120, 135, 190)
                else:
                    brush, text = QColor(124, 156, 255, 22), QColor(120, 135, 185)
                painter.setPen(QPen(QColor(124, 156, 255, 110), 1))
                painter.setBrush(brush)
                painter.drawRoundedRect(rect, 6, 6)
                painter.setPen(text)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
                x += width * unit
        painter.end()


class TrailWidget(QWidget):
    """Mini map of the screen that draws where the mouse has been."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(190)
        self.trail = deque(maxlen=250)
        self.points = []
        self.bounds = (0, 0, 1920, 1080)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bx, by, bw, bh = self.bounds
        bw, bh = max(1, bw), max(1, bh)
        w, h = self.width(), self.height()
        scale = max(0.0001, min((w - 16) / bw, (h - 16) / bh))
        ox = (w - bw * scale) / 2
        oy = (h - bh * scale) / 2

        def mp(x, y):
            return int(ox + (x - bx) * scale), int(oy + (y - by) * scale)

        painter.setPen(QPen(QColor(124, 156, 255, 150), 1))
        painter.setBrush(QColor(124, 156, 255, 25))
        painter.drawRoundedRect(int(ox), int(oy), int(bw * scale), int(bh * scale), 6, 6)
        n = len(self.trail)
        for i in range(1, n):
            painter.setPen(QPen(QColor(124, 156, 255, int(40 + 215 * i / n)), 2))
            x1, y1 = mp(*self.trail[i - 1])
            x2, y2 = mp(*self.trail[i])
            painter.drawLine(x1, y1, x2, y2)
        painter.setBrush(QColor(212, 73, 93))
        for idx, (x, y) in enumerate(self.points, 1):
            px, py = mp(x, y)
            painter.setPen(QPen(QColor(255, 255, 255), 1))
            painter.drawEllipse(px - 7, py - 7, 14, 14)
            painter.setPen(QColor(212, 73, 93))
            painter.drawText(px + 10, py - 8, str(idx))
        if n:
            px, py = mp(*self.trail[-1])
            painter.setBrush(QColor(102, 214, 167))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(px - 5, py - 5, 10, 10)
        painter.end()


class ClickPilotWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ClickPilot")
        self.resize(1160, 780)
        self.setMinimumSize(940, 640)
        self.worker = None
        self.hotkey_listener = None
        self.hotkey_bridge = HotkeyBridge()
        self.hotkey_bridge.toggle_requested.connect(self.toggle_from_hotkey)
        self.hotkey_bridge.point_requested.connect(self.add_point)
        self.hotkey_bridge.trigger_pressed.connect(self.on_trigger_pressed)
        self.hotkey_bridge.record_requested.connect(self.toggle_recording)
        self.hotkey_bridge.mark_requested.connect(self.mark_click_point)
        self.hotkey_bridge.play_requested.connect(self.toggle_playback)
        self.hotkey_bridge.trigger_released.connect(self.on_trigger_released)
        self.hotkey_bridge.key_event.connect(self.on_key_event)
        self.settings = {**DEFAULTS, **self.load_json(SETTINGS_FILE, {})}
        self.profiles = self.load_json(
            PROFILES_FILE, {"Default": {k: DEFAULTS[k] for k in PROFILE_KEYS}})
        self.total_clicks = 0
        self.current_page = 0
        self.running = False
        self.last_reason = "Ready"
        self.active_hotkeys = None
        self.capture_timer = None
        self.capture_left = 0
        self.run_started = 0.0
        self.minimized_by_run = False
        self.saved_points = []
        self.tracker_last = None
        self.tracker_speed = 0.0
        self.mouse_reader = MouseController() if PYNPUT_OK else None
        self.mouse_trigger_listener = None
        self.key_listener = None
        self.macros = self.load_json(MACROS_FILE, {})
        last = self.macros.get("__last__", {})
        self.macro_events = [tuple(e) for e in last.get("events", [])]
        self.macro_marks = [tuple(m) for m in last.get("marks", [])]
        self.recorder = None
        self.recording = False
        self.playing = False
        self.player = None
        self.rec_mouse_listener = None
        self.rec_key_listener = None
        self.macro_last_reason = "Ready"
        self.play_progress = (0, 0)
        self.guard_cache = None
        self.warned_conflict = False
        self.macro_timer = QTimer(self)
        self.macro_timer.timeout.connect(self.on_macro_tick)
        self.key_stats = KeyStats()
        self.tracker_mode = 0  # 0 = mouse, 1 = keyboard
        self.key_timer = QTimer(self)
        self.key_timer.timeout.connect(self.refresh_held)
        self.tracker_timer = QTimer(self)
        self.tracker_timer.timeout.connect(self.tracker_tick)
        self.build_ui()
        self.apply_theme()
        self.load_settings_into_ui()
        self.start_hotkey_listener()
        self.guard_timer = QTimer(self)
        self.guard_timer.timeout.connect(self.update_guard)
        self.guard_timer.start(150)
        self.update_state("Ready")
        if not PYNPUT_OK:
            QMessageBox.warning(
                self, "Dependency missing",
                "The pynput package is not available. Run install.bat before using click automation."
            )

    def load_json(self, path, fallback):
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return fallback

    def save_json(self, path, data):
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    PAGE_TITLES = ["Dashboard", "Auto Clicker", "Macro Recorder", "Tracker", "Profiles", "Settings", "About"]
    PAGE_MACRO = 2
    PAGE_TRACKER = 3
    PAGE_PROFILES = 4

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(230)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 22, 18, 18)
        side.setSpacing(10)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(10)
        pix = QPixmap(str(resource_path("assets/icon.png")))
        if not pix.isNull():
            icon_label = QLabel()
            icon_label.setPixmap(pix.scaled(
                40, 40, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            logo_row.addWidget(icon_label)
        logo = QLabel("CLICKPILOT")
        logo.setObjectName("logo")
        logo_row.addWidget(logo)
        logo_row.addStretch(1)
        side.addLayout(logo_row)
        subtitle = QLabel("AUTOMATION STUDIO")
        subtitle.setObjectName("eyebrow")
        side.addWidget(subtitle)
        side.addSpacing(24)

        self.nav_buttons = []
        for idx, label in enumerate(self.PAGE_TITLES):
            btn = QPushButton(label)
            btn.setObjectName("navButton")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked=False, i=idx: self.show_page(i))
            side.addWidget(btn)
            self.nav_buttons.append(btn)
        side.addStretch(1)
        side_note = QLabel("LOCAL • NO ACCOUNT\nYour settings stay on this PC.")
        side_note.setObjectName("sideNote")
        side.addWidget(side_note)
        root.addWidget(sidebar)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(28, 24, 28, 24)
        content_layout.setSpacing(18)
        root.addWidget(content, 1)

        top = QHBoxLayout()
        self.page_title = QLabel("Dashboard")
        self.page_title.setObjectName("pageTitle")
        top.addWidget(self.page_title)
        top.addStretch(1)
        self.status_badge = QLabel("● READY")
        self.status_badge.setObjectName("statusBadge")
        top.addWidget(self.status_badge)
        content_layout.addLayout(top)

        self.pages = QStackedWidget()
        content_layout.addWidget(self.pages, 1)

        self.pages.addWidget(self.make_dashboard_page())
        self.pages.addWidget(self.make_clicker_page())
        self.pages.addWidget(self.make_macro_page())
        self.pages.addWidget(self.make_tracker_page())
        self.pages.addWidget(self.make_profiles_page())
        self.pages.addWidget(self.make_settings_page())
        self.pages.addWidget(self.make_about_page())
        self.show_page(0)

    def card(self, title, subtitle=None):
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("cardTitle")
        layout.addWidget(heading)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("muted")
            sub.setWordWrap(True)
            layout.addWidget(sub)
        return frame, layout

    def make_interval_spin(self):
        spin = QDoubleSpinBox()
        spin.setDecimals(1)
        spin.setRange(0, 60000)
        spin.setSingleStep(1)
        spin.setSuffix(" ms")
        spin.setSpecialValueText("0 ms (max speed)")
        return spin

    def make_dashboard_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(16)

        hero, hero_l = self.card("Your automation workspace",
            "A fast, keyboard-friendly auto clicker with saved profiles, a mouse tracker and an always-available stop key.")
        hero_text = QLabel("Set your interval, choose a mouse button, and start only when the target app or page is ready. "
                           "Press the global hotkey (default F6) to start and stop from anywhere.")
        hero_text.setObjectName("muted")
        hero_text.setWordWrap(True)
        hero_l.addWidget(hero_text)
        row = QHBoxLayout()
        self.dashboard_start = QPushButton("▶  Start clicking")
        self.dashboard_start.setObjectName("primary")
        self.dashboard_start.clicked.connect(self.start_clicking)
        self.dashboard_stop = QPushButton("■  Emergency stop")
        self.dashboard_stop.setObjectName("danger")
        self.dashboard_stop.clicked.connect(self.stop_clicking)
        row.addWidget(self.dashboard_start)
        row.addWidget(self.dashboard_stop)
        row.addStretch(1)
        hero_l.addLayout(row)
        layout.addWidget(hero)

        stats = QGridLayout()
        self.stat_status = self.stat_card("STATUS", "Ready")
        self.stat_clicks = self.stat_card("SESSION CLICKS", "0")
        self.stat_cps = self.stat_card("CLICKS / SEC", "0")
        self.stat_interval = self.stat_card("INTERVAL", "100 ms")
        self.stat_hotkey = self.stat_card("START / STOP", "F6")
        for i, widget in enumerate([self.stat_status, self.stat_clicks, self.stat_cps,
                                    self.stat_interval, self.stat_hotkey]):
            stats.addWidget(widget, 0, i)
        layout.addLayout(stats)

        quick, quick_l = self.card("Quick settings", "The same controls are available on the Auto Clicker page.")
        quick_form = QFormLayout()
        self.quick_interval = self.make_interval_spin()
        self.quick_interval.valueChanged.connect(self.sync_quick_interval)
        quick_form.addRow("Click interval", self.quick_interval)
        self.quick_button = QComboBox()
        self.quick_button.addItems(["Left", "Right", "Middle"])
        self.quick_button.currentTextChanged.connect(self.sync_quick_button)
        quick_form.addRow("Mouse button", self.quick_button)
        quick_l.addLayout(quick_form)
        layout.addWidget(quick)
        layout.addStretch(1)
        return page

    def stat_card(self, label, value):
        frame = QFrame()
        frame.setObjectName("statCard")
        l = QVBoxLayout(frame)
        l.setContentsMargins(14, 14, 14, 14)
        a = QLabel(label)
        a.setObjectName("eyebrow")
        b = QLabel(value)
        b.setObjectName("statValue")
        l.addWidget(a)
        l.addWidget(b)
        frame.value_label = b
        return frame

    def make_clicker_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setSpacing(14)
        intro = QLabel("Auto Clicker")
        intro.setObjectName("sectionTitle")
        outer.addWidget(intro)
        desc = QLabel("Choose how fast and how often to click. Turn on “Run until I stop it” to click without any limit.")
        desc.setObjectName("muted")
        outer.addWidget(desc)

        grid = QGridLayout()
        grid.setSpacing(14)
        general, gl = self.card("Click behavior")
        form = QFormLayout()
        self.interval_spin = self.make_interval_spin()
        self.interval_spin.valueChanged.connect(self.sync_main_interval)
        form.addRow("Interval", self.interval_spin)
        chips = QHBoxLayout()
        for label, value in [("Max speed", 0), ("1 ms", 1), ("10 ms", 10), ("100 ms", 100), ("1 s", 1000)]:
            chip = QPushButton(label)
            chip.setObjectName("chip")
            chip.clicked.connect(lambda checked=False, v=value: self.interval_spin.setValue(v))
            chips.addWidget(chip)
        chips.addStretch(1)
        form.addRow("", chips)
        self.click_type_combo = QComboBox()
        self.click_type_combo.addItems(list(CLICK_TYPES))
        self.click_type_combo.currentTextChanged.connect(lambda _v: self.update_stats())
        form.addRow("Clicks per step", self.click_type_combo)
        self.button_combo = QComboBox()
        self.button_combo.addItems(["Left", "Right", "Middle"])
        self.button_combo.currentTextChanged.connect(self.sync_main_button)
        form.addRow("Mouse button", self.button_combo)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Current cursor", "Fixed position"])
        form.addRow("Position mode", self.mode_combo)
        self.x_spin = QSpinBox()
        self.x_spin.setRange(-32000, 32000)
        self.y_spin = QSpinBox()
        self.y_spin.setRange(-32000, 32000)
        xy = QHBoxLayout()
        xy.addWidget(QLabel("X"))
        xy.addWidget(self.x_spin)
        xy.addWidget(QLabel("Y"))
        xy.addWidget(self.y_spin)
        form.addRow("Fixed coordinates", xy)
        self.pick_position_btn = QPushButton("Capture current mouse position")
        self.pick_position_btn.clicked.connect(self.capture_position)
        form.addRow("", self.pick_position_btn)
        gl.addLayout(form)
        self.speed_hint = QLabel("")
        self.speed_hint.setObjectName("muted")
        self.speed_hint.setWordWrap(True)
        gl.addWidget(self.speed_hint)

        repeat, rl = self.card("Run limits")
        rform = QFormLayout()
        self.unlimited_check = QCheckBox("Run until I stop it (unlimited)")
        self.unlimited_check.toggled.connect(self.on_unlimited_toggled)
        rform.addRow(self.unlimited_check)
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setRange(1, 100000000)
        self.repeat_spin.setSuffix(" clicks")
        rform.addRow("Stop after", self.repeat_spin)
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 60000)
        self.delay_spin.setSuffix(" ms")
        self.delay_spin.setToolTip("Optional delay before the first click.")
        rform.addRow("Initial delay", self.delay_spin)
        rl.addLayout(rform)
        note = QLabel("Safety: keep the target window visible and test with a small click count first. "
                      "The hotkey stops a running session from any program.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        rl.addWidget(note)
        rl.addStretch(1)

        trigger, tg = self.card("Start / stop trigger")
        tform = QFormLayout()
        self.trigger_type_combo = QComboBox()
        self.trigger_type_combo.addItems(TRIGGER_TYPES)
        self.trigger_type_combo.currentTextChanged.connect(self.on_trigger_type_changed)
        tform.addRow("Trigger with", self.trigger_type_combo)
        self.hotkey_edit = QLineEdit("F6")
        self.hotkey_edit.setPlaceholderText("F6")
        self.hotkey_edit.setToolTip("Examples: F6, F8, Ctrl+Shift+S. Click Save settings to apply.")
        tform.addRow("Keyboard key", self.hotkey_edit)
        self.trigger_mouse_combo = QComboBox()
        self.trigger_mouse_combo.addItems(list(TRIGGER_MOUSE))
        self.trigger_mouse_combo.currentTextChanged.connect(lambda _v: self.update_stats())
        tform.addRow("Mouse button", self.trigger_mouse_combo)
        self.trigger_mode_combo = QComboBox()
        self.trigger_mode_combo.addItems(TRIGGER_MODES)
        tform.addRow("Mouse mode", self.trigger_mode_combo)
        tg.addLayout(tform)
        trigger_hint = QLabel("Works in any program. With a mouse trigger the button press is still passed on to the "
                              "program under the cursor, so choose a button it doesn't use. "
                              "“Hold to click” clicks only while the button is held down. Click Save settings to apply.")
        trigger_hint.setObjectName("muted")
        trigger_hint.setWordWrap(True)
        tg.addWidget(trigger_hint)

        grid.addWidget(general, 0, 0, 2, 1)
        grid.addWidget(repeat, 0, 1)
        grid.addWidget(trigger, 1, 1)
        outer.addLayout(grid)

        actions = QHBoxLayout()
        self.start_btn = QPushButton("▶  Start")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_clicking)
        self.stop_btn = QPushButton("■  Stop now")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.clicked.connect(self.stop_clicking)
        self.pause_btn = QPushButton("Ⅱ  Pause")
        self.pause_btn.clicked.connect(self.pause_clicking)
        self.save_settings_btn = QPushButton("Save settings")
        self.save_settings_btn.clicked.connect(self.persist_settings)
        for b in [self.start_btn, self.pause_btn, self.stop_btn, self.save_settings_btn]:
            actions.addWidget(b)
        actions.addStretch(1)
        outer.addLayout(actions)
        outer.addStretch(1)
        return page

    def make_macro_page(self):
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setSpacing(14)
        desc = QLabel("Record your mouse path, clicks and key presses once, then play them back. Press the mark key "
                      "(F9) while recording to mark a spot that should be clicked. Press the play key (F8) and "
                      "ClickPilot jumps to the start point and repeats everything: the same path, the same timing, "
                      "and every key held exactly as long as you held it.")
        desc.setObjectName("muted")
        desc.setWordWrap(True)
        outer.addWidget(desc)

        grid = QGridLayout()
        grid.setSpacing(14)

        rec, rl = self.card("1 · Record")
        rform = QFormLayout()
        self.macro_mouse_check = QCheckBox("Mouse movement and clicks")
        rform.addRow("Record", self.macro_mouse_check)
        self.macro_keys_check = QCheckBox("Keyboard (keys and how long they are held)")
        rform.addRow("", self.macro_keys_check)
        self.record_hotkey_edit = QLineEdit("F10")
        rform.addRow("Record start / stop key", self.record_hotkey_edit)
        self.mark_hotkey_edit = QLineEdit("F9")
        rform.addRow("Mark click point key", self.mark_hotkey_edit)
        rl.addLayout(rform)
        row = QHBoxLayout()
        self.record_btn = QPushButton("●  Record")
        self.record_btn.setObjectName("primary")
        self.record_btn.clicked.connect(self.toggle_recording)
        self.mark_btn = QPushButton("Mark click point")
        self.mark_btn.clicked.connect(self.mark_click_point)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear_macro)
        for b in (self.record_btn, self.mark_btn, clear_btn):
            row.addWidget(b)
        row.addStretch(1)
        rl.addLayout(row)
        self.macro_summary = QLabel("")
        self.macro_summary.setObjectName("muted")
        self.macro_summary.setWordWrap(True)
        rl.addWidget(self.macro_summary)
        rl.addStretch(1)

        play, pl = self.card("2 · Play back")
        pform = QFormLayout()
        self.macro_speed_spin = QDoubleSpinBox()
        self.macro_speed_spin.setRange(0.1, 10.0)
        self.macro_speed_spin.setDecimals(2)
        self.macro_speed_spin.setSingleStep(0.1)
        self.macro_speed_spin.setSuffix(" ×")
        pform.addRow("Speed", self.macro_speed_spin)
        self.macro_loop_check = QCheckBox("Repeat until I stop it")
        self.macro_loop_check.toggled.connect(lambda checked: self.macro_repeat_spin.setEnabled(not checked))
        pform.addRow("Repeat", self.macro_loop_check)
        self.macro_repeat_spin = QSpinBox()
        self.macro_repeat_spin.setRange(1, 1000000)
        self.macro_repeat_spin.setSuffix(" times")
        pform.addRow("", self.macro_repeat_spin)
        self.macro_pause_spin = QSpinBox()
        self.macro_pause_spin.setRange(0, 600000)
        self.macro_pause_spin.setSuffix(" ms")
        pform.addRow("Pause between repeats", self.macro_pause_spin)
        self.macro_delay_spin = QSpinBox()
        self.macro_delay_spin.setRange(0, 60000)
        self.macro_delay_spin.setSuffix(" ms")
        pform.addRow("Start delay", self.macro_delay_spin)
        self.play_hotkey_edit = QLineEdit("F8")
        pform.addRow("Play / stop key", self.play_hotkey_edit)
        pl.addLayout(pform)
        row = QHBoxLayout()
        self.play_btn = QPushButton("▶  Play")
        self.play_btn.setObjectName("primary")
        self.play_btn.clicked.connect(self.start_playback)
        self.play_stop_btn = QPushButton("■  Stop")
        self.play_stop_btn.setObjectName("danger")
        self.play_stop_btn.clicked.connect(self.stop_playback)
        row.addWidget(self.play_btn)
        row.addWidget(self.play_stop_btn)
        row.addStretch(1)
        pl.addLayout(row)
        warn = QLabel("Playback presses real keys and clicks real buttons. Stop any time with the play key "
                      "or the Emergency stop button. Click Save settings (Auto Clicker page) after changing keys.")
        warn.setObjectName("muted")
        warn.setWordWrap(True)
        pl.addWidget(warn)
        pl.addStretch(1)

        grid.addWidget(rec, 0, 0)
        grid.addWidget(play, 0, 1)
        outer.addLayout(grid)

        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        prev, vl = self.card("Recorded path", "Blue line: mouse path. Red dots: marked click points.")
        self.macro_preview = TrailWidget()
        self.macro_preview.setMinimumHeight(150)
        vl.addWidget(self.macro_preview, 1)
        bottom.addWidget(prev, 3)
        saved, sl = self.card("Saved macros")
        self.macro_list = QListWidget()
        self.macro_list.setMaximumHeight(120)
        sl.addWidget(self.macro_list)
        srow = QHBoxLayout()
        for text, handler in (("Save as…", self.save_macro_as), ("Load", self.load_selected_macro),
                              ("Delete", self.delete_selected_macro)):
            b = QPushButton(text)
            b.clicked.connect(handler)
            srow.addWidget(b)
        sl.addLayout(srow)
        bottom.addWidget(saved, 2)
        outer.addLayout(bottom)
        outer.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        return scroll

    def pos_in_window(self, x, y):
        r = self.guard_cache
        return bool(r) and r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]

    @Slot()
    def toggle_recording(self):
        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self):
        if not PYNPUT_OK or self.recording or self.playing or self.running:
            return
        cfg = self.collect_config()
        tokens = set()
        for key in ("record_hotkey", "mark_hotkey", "play_hotkey", "hotkey", "point_hotkey"):
            tokens |= hotkey_tokens(cfg[key])
        self.guard_cache = self.compute_guard()
        rec = MacroRecorder(cfg["macro_record_mouse"], cfg["macro_record_keys"],
                            ignore_pos=self.pos_in_window, ignore_tokens=tokens)
        rec.start(time.perf_counter())
        self.recorder = rec

        def on_move(x, y):
            rec.on_move(x, y, time.perf_counter())

        def on_click(x, y, button, pressed):
            rec.on_click(x, y, getattr(button, "name", str(button)), pressed, time.perf_counter())

        def on_press(key):
            rec.on_key(key_token(key), True, time.perf_counter())

        def on_release(key):
            rec.on_key(key_token(key), False, time.perf_counter())

        try:
            if cfg["macro_record_mouse"]:
                self.rec_mouse_listener = MouseListener(on_move=on_move, on_click=on_click)
                self.rec_mouse_listener.start()
            if cfg["macro_record_keys"]:
                self.rec_key_listener = KeyListener(on_press=on_press, on_release=on_release)
                self.rec_key_listener.start()
        except Exception:
            self.stop_recording(save=False)
            self.status_badge.setText("● RECORDING ERROR")
            return
        self.recording = True
        self.macro_timer.start(250)
        self.status_badge.setText("● RECORDING")
        self.update_macro_ui()

    def stop_recording(self, save=True):
        for attr in ("rec_mouse_listener", "rec_key_listener"):
            listener = getattr(self, attr)
            if listener:
                try:
                    listener.stop()
                except Exception:
                    pass
                setattr(self, attr, None)
        was_recording = self.recording
        self.recording = False
        if self.recorder and save and was_recording:
            self.macro_events = self.recorder.finish(time.perf_counter())
            self.macro_marks = list(self.recorder.marks)
            self.autosave_last_macro()
            self.status_badge.setText("● RECORDING SAVED")
        self.recorder = None
        if not self.playing:
            self.macro_timer.stop()
        self.refresh_macro_preview()
        self.update_macro_ui()

    @Slot()
    def mark_click_point(self):
        if not self.recording or not self.recorder or not PYNPUT_OK:
            return
        x, y = self.mouse_reader.position
        self.recorder.mark(x, y, time.perf_counter())
        self.update_macro_ui()

    def clear_macro(self):
        if self.recording or self.playing:
            return
        self.macro_events = []
        self.macro_marks = []
        self.autosave_last_macro()
        self.refresh_macro_preview()
        self.update_macro_ui()

    @Slot()
    def toggle_playback(self):
        if self.playing:
            self.stop_playback()
        else:
            self.start_playback()

    def start_playback(self):
        if not PYNPUT_OK or self.playing or self.recording or self.running:
            return
        if not self.macro_events:
            self.status_badge.setText("● NOTHING RECORDED")
            return
        cfg = self.collect_config()
        self.player = MacroPlayer(self.macro_events, cfg)
        self.player.guard_rect = self.compute_guard()
        self.player.status.connect(self.on_player_status)
        self.player.progress.connect(self.on_player_progress)
        self.player.finished_reason.connect(self.on_player_reason)
        self.player.finished.connect(self.on_player_finished)
        self.playing = True
        self.play_progress = (0, 0)
        self.macro_timer.start(250)
        self.status_badge.setText("● PLAYING")
        self.player.start()
        self.update_macro_ui()
        if cfg["minimize_on_start"]:
            self.minimized_by_run = True
            self.showMinimized()

    def on_player_status(self, text):
        self.status_badge.setText("● " + text.upper())

    def on_player_progress(self, loop, total):
        self.play_progress = (loop, total)

    def on_player_reason(self, reason):
        self.macro_last_reason = reason

    def stop_playback(self):
        if self.player:
            self.player.stop()

    def on_player_finished(self):
        player = self.player
        if player is not None:
            player.wait()
        self.player = None
        self.playing = False
        if not self.recording:
            self.macro_timer.stop()
        self.status_badge.setText("● MACRO " + self.macro_last_reason.upper())
        if self.minimized_by_run:
            self.minimized_by_run = False
            self.showNormal()
            self.activateWindow()
        self.update_macro_ui()

    def on_macro_tick(self):
        self.update_macro_ui()
        if self.recording:
            self.refresh_macro_preview()

    def update_macro_ui(self):
        if not hasattr(self, "macro_summary"):
            return
        live = self.recording and self.recorder is not None
        events = self.recorder.events if live else self.macro_events
        marks = self.recorder.marks if live else self.macro_marks
        duration = max((e[0] for e in events), default=0.0)
        if live:
            text = f"● Recording… {len(events):,} events, {len(marks)} marked click points. Do your moves, then stop."
        elif self.playing:
            loop, total = self.play_progress
            text = f"▶ Playing… repeat {loop}" + (f" of {total}" if total else "")
        elif events:
            text = f"{len(events):,} events · {duration:.1f} s · {len(marks)} marked click points. Ready to play."
        else:
            text = "Nothing recorded yet. Press Record (or F10), do your moves, press the key again to stop."
        self.macro_summary.setText(text)
        self.record_btn.setText("■  Stop recording" if self.recording else "●  Record")
        self.record_btn.setEnabled(not (self.playing or self.running))
        self.mark_btn.setEnabled(self.recording)
        self.play_btn.setEnabled(bool(self.macro_events) and not (self.recording or self.playing or self.running))
        self.play_stop_btn.setEnabled(self.playing)

    def refresh_macro_preview(self):
        if not hasattr(self, "macro_preview"):
            return
        live = self.recording and self.recorder is not None
        events = list(self.recorder.events) if live else self.macro_events
        marks = list(self.recorder.marks) if live else self.macro_marks
        points = [(e[2], e[3]) if e[1] == "move" else (e[4], e[5]) for e in events if e[1] in ("move", "mouse")]
        step = max(1, len(points) // 250)
        self.macro_preview.bounds = self.screen_bounds()
        self.macro_preview.trail.clear()
        self.macro_preview.trail.extend(points[::step])
        self.macro_preview.points = list(marks)
        self.macro_preview.update()

    def autosave_last_macro(self):
        self.macros["__last__"] = {"events": [list(e) for e in self.macro_events],
                                   "marks": [list(m) for m in self.macro_marks]}
        self.save_json(MACROS_FILE, self.macros)

    def refresh_macro_list(self):
        if not hasattr(self, "macro_list"):
            return
        self.macro_list.clear()
        for name in sorted(n for n in self.macros if n != "__last__"):
            self.macro_list.addItem(name)

    def save_macro_as(self):
        if not self.macro_events:
            QMessageBox.information(self, "Nothing to save", "Record a macro first.")
            return
        name, ok = QInputDialog.getText(self, "Save macro", "Macro name:")
        if not ok or not name.strip() or name.strip() == "__last__":
            return
        self.macros[name.strip()] = {"events": [list(e) for e in self.macro_events],
                                     "marks": [list(m) for m in self.macro_marks]}
        self.save_json(MACROS_FILE, self.macros)
        self.refresh_macro_list()

    def load_selected_macro(self):
        item = self.macro_list.currentItem()
        if not item or self.recording or self.playing:
            return
        data = self.macros.get(item.text())
        if data:
            self.macro_events = [tuple(e) for e in data.get("events", [])]
            self.macro_marks = [tuple(m) for m in data.get("marks", [])]
            self.autosave_last_macro()
            self.refresh_macro_preview()
            self.update_macro_ui()
            self.status_badge.setText("● MACRO LOADED")

    def delete_selected_macro(self):
        item = self.macro_list.currentItem()
        if item and item.text() in self.macros:
            del self.macros[item.text()]
            self.save_json(MACROS_FILE, self.macros)
            self.refresh_macro_list()

    def make_tracker_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setSpacing(12)
        switch = QHBoxLayout()
        self.track_mouse_btn = QPushButton("Mouse")
        self.track_key_btn = QPushButton("Keyboard")
        for i, btn in enumerate([self.track_mouse_btn, self.track_key_btn]):
            btn.setObjectName("segment")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked=False, idx=i: self.set_tracker_mode(idx))
            switch.addWidget(btn)
        switch.addStretch(1)
        outer.addLayout(switch)
        self.tracker_stack = QStackedWidget()
        self.tracker_stack.addWidget(self.make_mouse_view())
        self.tracker_stack.addWidget(self.make_keyboard_view())
        outer.addWidget(self.tracker_stack, 1)
        self.track_mouse_btn.setChecked(True)
        return page

    def make_keyboard_view(self):
        view = QWidget()
        outer = QVBoxLayout(view)
        outer.setSpacing(14)

        live, ll = self.card("Live keyboard",
                             "Press any key: it lights up while held. Brighter blue keys were used more often.")
        self.keyboard_widget = KeyboardWidget()
        ll.addWidget(self.keyboard_widget, 1)
        self.held_label = QLabel("Held: —")
        self.held_label.setObjectName("keyHeld")
        ll.addWidget(self.held_label)
        privacy = QLabel("Privacy: only key names and hold times are shown. This works only while this view is open, "
                         "and nothing is saved to disk.")
        privacy.setObjectName("muted")
        privacy.setWordWrap(True)
        ll.addWidget(privacy)
        outer.addWidget(live, 3)

        stats, sl = self.card("Key statistics")
        row = QHBoxLayout()
        self.key_table = QTableWidget(0, 5)
        self.key_table.setHorizontalHeaderLabels(["Key", "Presses", "Last hold", "Longest hold", "Total hold"])
        self.key_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.key_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.key_table.verticalHeader().setVisible(False)
        self.key_table.setMinimumHeight(110)
        row.addWidget(self.key_table, 3)
        self.key_log = QListWidget()
        row.addWidget(self.key_log, 2)
        sl.addLayout(row)
        clear_btn = QPushButton("Clear statistics")
        clear_btn.clicked.connect(self.clear_keys)
        sl.addWidget(clear_btn, 0, Qt.AlignmentFlag.AlignLeft)
        outer.addWidget(stats, 2)
        return view

    def set_tracker_mode(self, index):
        self.tracker_mode = index
        self.tracker_stack.setCurrentIndex(index)
        self.track_mouse_btn.setChecked(index == 0)
        self.track_key_btn.setChecked(index == 1)
        self.update_tracking_state()

    def update_tracking_state(self):
        on_page = self.current_page == self.PAGE_TRACKER
        if on_page and self.tracker_mode == 0:
            self.start_tracker()
        else:
            self.stop_tracker()
        if on_page and self.tracker_mode == 1:
            self.start_key_tracking()
        else:
            self.stop_key_tracking()

    def start_key_tracking(self):
        if not PYNPUT_OK or self.key_listener:
            return
        bridge = self.hotkey_bridge

        def on_press(key):
            bridge.key_event.emit(key_name(key), True, time.perf_counter())

        def on_release(key):
            bridge.key_event.emit(key_name(key), False, time.perf_counter())

        try:
            self.key_listener = KeyListener(on_press=on_press, on_release=on_release)
            self.key_listener.start()
        except Exception:
            self.key_listener = None
            self.status_badge.setText("● KEYBOARD ERROR")
            return
        self.key_timer.start(50)

    def stop_key_tracking(self):
        if self.key_listener:
            try:
                self.key_listener.stop()
            except Exception:
                pass
            self.key_listener = None
        self.key_timer.stop()
        self.key_stats.down.clear()
        if hasattr(self, "keyboard_widget"):
            self.keyboard_widget.pressed.clear()
            self.keyboard_widget.update()
            self.held_label.setText("Held: —")

    @Slot(str, bool, float)
    def on_key_event(self, name, pressed, t):
        if self.tracker_mode != 1 or self.current_page != self.PAGE_TRACKER:
            return
        if pressed:
            if not self.key_stats.press(name, t):
                return
            self.keyboard_widget.pressed.add(name)
        else:
            duration = self.key_stats.release(name, t)
            self.keyboard_widget.pressed.discard(name)
            if duration is None:
                return
            self.key_log.insertItem(0, f"{name}   held {fmt_duration(duration)}")
            while self.key_log.count() > 200:
                self.key_log.takeItem(self.key_log.count() - 1)
        self.keyboard_widget.counts = self.key_stats.counts()
        self.keyboard_widget.update()
        self.refresh_key_table()
        self.refresh_held()

    def refresh_held(self):
        held = self.key_stats.held(time.perf_counter())
        if held:
            self.held_label.setText("Held: " + "   ·   ".join(f"{n}  {fmt_duration(d)}" for n, d in held))
        else:
            self.held_label.setText("Held: —")

    def refresh_key_table(self):
        rows = sorted(self.key_stats.stats.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
        self.key_table.setRowCount(len(rows))
        for r, (name, st) in enumerate(rows):
            values = [name, str(st["count"]), fmt_duration(st["last"]),
                      fmt_duration(st["longest"]), fmt_duration(st["total"])]
            for c, value in enumerate(values):
                self.key_table.setItem(r, c, QTableWidgetItem(value))

    def clear_keys(self):
        self.key_stats.clear()
        self.keyboard_widget.pressed.clear()
        self.keyboard_widget.counts = {}
        self.keyboard_widget.update()
        self.key_table.setRowCount(0)
        self.key_log.clear()
        self.refresh_held()

    def on_trigger_type_changed(self, text):
        use_mouse = text == "Mouse button"
        self.hotkey_edit.setEnabled(not use_mouse)
        self.trigger_mouse_combo.setEnabled(use_mouse)
        self.trigger_mode_combo.setEnabled(use_mouse)
        self.update_stats()

    @Slot()
    def on_trigger_pressed(self):
        if self.trigger_mode_combo.currentText() == TRIGGER_MODES[1]:  # hold to click
            if not self.running:
                self.start_clicking()
        else:
            self.toggle_from_hotkey()

    @Slot()
    def on_trigger_released(self):
        if self.running:
            self.stop_clicking()

    def make_mouse_view(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setSpacing(14)

        live, ll = self.card("Live mouse position",
                             "ClickPilot follows the mouse everywhere on your screen, even outside this window.")
        self.coords_label = QLabel("X —     Y —")
        self.coords_label.setObjectName("bigCoords")
        ll.addWidget(self.coords_label)
        self.speed_label = QLabel("Speed: 0 px/s")
        self.speed_label.setObjectName("muted")
        ll.addWidget(self.speed_label)
        self.trail_widget = TrailWidget()
        ll.addWidget(self.trail_widget, 1)
        self.screen_label = QLabel("")
        self.screen_label.setObjectName("muted")
        ll.addWidget(self.screen_label)
        outer.addWidget(live, 3)

        pts, pl = self.card("Saved positions")
        self.points_hint = QLabel("")
        self.points_hint.setObjectName("muted")
        self.points_hint.setWordWrap(True)
        pl.addWidget(self.points_hint)
        self.points_list = QListWidget()
        self.points_list.setMaximumHeight(130)
        self.points_list.itemDoubleClicked.connect(lambda _item: self.use_selected_point())
        pl.addWidget(self.points_list)
        row = QHBoxLayout()
        save_btn = QPushButton("Save current position")
        save_btn.clicked.connect(self.add_point)
        use_btn = QPushButton("Use selected as click target")
        use_btn.setObjectName("primary")
        use_btn.clicked.connect(self.use_selected_point)
        clear_trail_btn = QPushButton("Clear trail")
        clear_trail_btn.clicked.connect(self.clear_trail)
        clear_points_btn = QPushButton("Clear positions")
        clear_points_btn.clicked.connect(self.clear_points)
        for b in [save_btn, use_btn, clear_trail_btn, clear_points_btn]:
            row.addWidget(b)
        row.addStretch(1)
        pl.addLayout(row)
        outer.addWidget(pts, 2)
        return page

    def screen_bounds(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return (0, 0, 1920, 1080)
        dpr = screen.devicePixelRatio()
        vg = screen.virtualGeometry()
        return (int(vg.x() * dpr), int(vg.y() * dpr), int(vg.width() * dpr), int(vg.height() * dpr))

    def start_tracker(self):
        if not PYNPUT_OK or self.tracker_timer.isActive():
            return
        bounds = self.screen_bounds()
        self.trail_widget.bounds = bounds
        self.screen_label.setText(f"Screen area: {bounds[2]} × {bounds[3]} px")
        self.tracker_last = None
        self.tracker_timer.start(30)

    def stop_tracker(self):
        if self.tracker_timer.isActive():
            self.tracker_timer.stop()

    def tracker_tick(self):
        try:
            x, y = self.mouse_reader.position
        except Exception:
            return
        x, y = int(x), int(y)
        now = time.perf_counter()
        if self.tracker_last:
            lx, ly, lt = self.tracker_last
            dt = max(0.001, now - lt)
            speed = ((x - lx) ** 2 + (y - ly) ** 2) ** 0.5 / dt
            self.tracker_speed = 0.7 * self.tracker_speed + 0.3 * speed
        self.tracker_last = (x, y, now)
        self.coords_label.setText(f"X {x}     Y {y}")
        self.speed_label.setText(f"Speed: {self.tracker_speed:,.0f} px/s")
        trail = self.trail_widget.trail
        if not trail or trail[-1] != (x, y):
            trail.append((x, y))
        self.trail_widget.update()

    @Slot()
    def add_point(self):
        if not PYNPUT_OK:
            return
        x, y = self.mouse_reader.position
        x, y = int(x), int(y)
        self.saved_points.append((x, y))
        self.trail_widget.points = list(self.saved_points)
        self.points_list.addItem(QListWidgetItem(
            f"#{len(self.saved_points)}   X {x}   Y {y}   ({time.strftime('%H:%M:%S')})"))
        self.trail_widget.update()

    def use_selected_point(self):
        row = self.points_list.currentRow()
        if row < 0 or row >= len(self.saved_points):
            QMessageBox.information(self, "No position selected",
                                    "Select a saved position in the list first.")
            return
        x, y = self.saved_points[row]
        self.x_spin.setValue(x)
        self.y_spin.setValue(y)
        self.mode_combo.setCurrentText("Fixed position")
        self.status_badge.setText("● CLICK TARGET SET")

    def clear_trail(self):
        self.trail_widget.trail.clear()
        self.trail_widget.update()

    def clear_points(self):
        self.saved_points.clear()
        self.trail_widget.points = []
        self.points_list.clear()
        self.trail_widget.update()

    def on_unlimited_toggled(self, checked):
        self.repeat_spin.setEnabled(not checked)

    def apply_window_flags(self):
        want = self.always_top_check.isChecked()
        have = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if want != have:
            was_visible = self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, want)
            if was_visible:
                self.show()

    def open_settings_folder(self):
        try:
            if sys.platform == "win32":
                os.startfile(str(APP_DIR))
            else:
                QMessageBox.information(self, "Settings folder", str(APP_DIR))
        except Exception as exc:
            QMessageBox.warning(self, "Could not open folder", str(exc))

    def reset_settings(self):
        answer = QMessageBox.question(self, "Reset settings",
                                      "Reset all settings to their defaults? Saved profiles are kept.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.settings = DEFAULTS.copy()
        self.load_settings_into_ui()
        self.apply_theme()
        self.persist_settings()

    def make_profiles_page(self):
        page = QWidget()
        layout = QHBoxLayout(page)
        left, ll = self.card("Saved profiles", "Profiles are stored locally on this computer.")
        self.profile_list = QListWidget()
        ll.addWidget(self.profile_list)
        row = QHBoxLayout()
        self.profile_load_btn = QPushButton("Load")
        self.profile_load_btn.clicked.connect(self.load_selected_profile)
        self.profile_save_btn = QPushButton("Save as…")
        self.profile_save_btn.clicked.connect(self.save_profile_as)
        self.profile_delete_btn = QPushButton("Delete")
        self.profile_delete_btn.clicked.connect(self.delete_profile)
        row.addWidget(self.profile_load_btn)
        row.addWidget(self.profile_save_btn)
        row.addWidget(self.profile_delete_btn)
        ll.addLayout(row)
        right, rr = self.card("Profile tips")
        rr.addWidget(QLabel("Use profiles for different applications or repetitive tasks. Keep intervals conservative and confirm the target is correct before starting."))
        rr.addStretch(1)
        layout.addWidget(left, 2)
        layout.addWidget(right, 1)
        self.refresh_profiles()
        return page

    def make_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(14)

        look, ll = self.card("Appearance & window")
        form = QFormLayout()
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark", "Light"])
        self.theme_combo.currentTextChanged.connect(self.change_theme)
        form.addRow("Theme", self.theme_combo)
        self.always_top_check = QCheckBox("Keep ClickPilot above other windows")
        form.addRow("", self.always_top_check)
        self.minimize_check = QCheckBox("Minimize ClickPilot while clicking (it returns when clicking stops)")
        form.addRow("", self.minimize_check)
        ll.addLayout(form)
        layout.addWidget(look)

        safety, sl = self.card("Safety & hotkeys")
        sform = QFormLayout()
        self.protect_check = QCheckBox("Never click on ClickPilot's own window (recommended)")
        sform.addRow("", self.protect_check)
        self.point_hotkey_edit = QLineEdit("F7")
        self.point_hotkey_edit.setToolTip("Saves the current mouse position in the Mouse Tracker. Example: F7")
        sform.addRow("Save-position key", self.point_hotkey_edit)
        sl.addLayout(sform)
        hint = QLabel("The start/stop key is set on the Auto Clicker page. Keys work in every program. "
                      "Click “Save settings” to apply changes to the keys.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        sl.addWidget(hint)
        layout.addWidget(safety)

        data, dl = self.card("Data", "Settings and profiles are stored in a small folder in your user profile.")
        row = QHBoxLayout()
        open_btn = QPushButton("Open settings folder")
        open_btn.clicked.connect(self.open_settings_folder)
        reset_btn = QPushButton("Reset to defaults")
        reset_btn.clicked.connect(self.reset_settings)
        row.addWidget(open_btn)
        row.addWidget(reset_btn)
        row.addStretch(1)
        dl.addLayout(row)
        layout.addWidget(data)

        save = QPushButton("Save settings")
        save.setObjectName("primary")
        save.clicked.connect(self.persist_settings)
        save_row = QHBoxLayout()
        save_row.addWidget(save)
        save_row.addStretch(1)
        layout.addLayout(save_row)
        layout.addStretch(1)
        return page

    def make_about_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        card, cl = self.card("About ClickPilot")
        body = QLabel(
            "ClickPilot is a local-first automation utility. It does not require an account or a server. "
            "The desktop build can control the mouse on your computer with the permissions granted by your OS.\n\n"
            "Use automation only where permitted. Do not use it to manipulate online ads, bypass access controls, "
            "or violate a game's or website's terms. The app is provided as-is; test carefully before unattended use."
        )
        body.setWordWrap(True)
        body.setObjectName("muted")
        cl.addWidget(body)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def show_page(self, index):
        self.current_page = index
        self.pages.setCurrentIndex(index)
        self.page_title.setText(self.PAGE_TITLES[index])
        for i, btn in enumerate(self.nav_buttons):
            btn.setChecked(i == index)
        if index == self.PAGE_PROFILES:
            self.refresh_profiles()
        if index == self.PAGE_MACRO:
            self.refresh_macro_list()
            self.refresh_macro_preview()
        self.update_tracking_state()

    def apply_theme(self):
        if self.settings.get("theme", "Dark") == "Light":
            self.setStyleSheet("""
                QWidget { background:#f3f5f9; color:#182033; font-size:13px; }
                QLabel { background:transparent; }
                #sidebar { background:#ffffff; border-right:1px solid #dfe4ed; }
                #logo { font-size:20px; font-weight:800; color:#335dff; }
                #eyebrow { color:#778198; font-size:10px; font-weight:700; letter-spacing:1px; }
                #sideNote, #muted { color:#778198; }
                #pageTitle { font-size:26px; font-weight:800; }
                #sectionTitle { font-size:20px; font-weight:700; }
                #card, #statCard { background:#ffffff; border:1px solid #e0e5ee; border-radius:14px; }
                #cardTitle { font-size:15px; font-weight:700; }
                #statValue { font-size:20px; font-weight:800; }
                #navButton { text-align:left; padding:12px; border:0; border-radius:8px; background:transparent; }
                #navButton:checked { background:#e7edff; color:#3159f5; font-weight:700; }
                QPushButton { padding:10px 14px; border:1px solid #d7deea; border-radius:8px; background:#fff; }
                QPushButton:hover { border-color:#7891ff; }
                QPushButton#primary { background:#3159f5; color:white; border:0; font-weight:700; }
                QPushButton#danger { background:#c9374b; color:white; border:0; font-weight:700; }
                QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget { background:#fff; border:1px solid #d7deea; border-radius:7px; padding:7px; }
                #statusBadge { color:#1a8f62; font-weight:700; }
                QCheckBox { background:transparent; }
                #chip { padding:4px 10px; font-size:12px; }
                #bigCoords { font-size:34px; font-weight:800; color:#335dff; }
                #keyHeld { font-size:18px; font-weight:700; }
                #segment { padding:8px 26px; }
                #segment:checked { background:#335dff; color:#ffffff; border-color:#335dff; font-weight:700; }
                QHeaderView::section { background:#e9eef8; color:#182033; padding:6px; border:0; }
                QTableWidget { background:#ffffff; gridline-color:#e3e8f2; }
            """)
        else:
            self.setStyleSheet("""
                QWidget { background:#0b1020; color:#edf1ff; font-size:13px; }
                QLabel { background:transparent; }
                #sidebar { background:#080c18; border-right:1px solid #202943; }
                #logo { font-size:20px; font-weight:800; color:#7c9cff; }
                #eyebrow { color:#7e8aa9; font-size:10px; font-weight:700; letter-spacing:1px; }
                #sideNote, #muted { color:#8995b3; }
                #pageTitle { font-size:26px; font-weight:800; }
                #sectionTitle { font-size:20px; font-weight:700; }
                #card, #statCard { background:#111a2e; border:1px solid #263452; border-radius:14px; }
                #cardTitle { font-size:15px; font-weight:700; }
                #statValue { font-size:20px; font-weight:800; }
                #navButton { text-align:left; padding:12px; border:0; border-radius:8px; background:transparent; }
                #navButton:checked { background:#1a2b52; color:#9ab1ff; font-weight:700; }
                QPushButton { padding:10px 14px; border:1px solid #30405f; border-radius:8px; background:#17223a; }
                QPushButton:hover { border-color:#6e8dff; background:#1c2a49; }
                QPushButton#primary { background:#5478ff; color:white; border:0; font-weight:700; }
                QPushButton#danger { background:#d4495d; color:white; border:0; font-weight:700; }
                QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget { background:#0d1527; border:1px solid #30405f; border-radius:7px; padding:7px; }
                #statusBadge { color:#66d6a7; font-weight:700; }
                QCheckBox { background:transparent; }
                #chip { padding:4px 10px; font-size:12px; }
                #bigCoords { font-size:34px; font-weight:800; color:#7c9cff; }
                #keyHeld { font-size:18px; font-weight:700; }
                #segment { padding:8px 26px; }
                #segment:checked { background:#4c6bff; color:#ffffff; border-color:#4c6bff; font-weight:700; }
                QHeaderView::section { background:#16213d; color:#edf1ff; padding:6px; border:0; }
                QTableWidget { background:#0f172b; gridline-color:#22305a; }
            """)

    def load_settings_into_ui(self):
        s = {**DEFAULTS, **self.settings}
        self.interval_spin.setValue(float(s["interval_ms"]))
        self.quick_interval.setValue(float(s["interval_ms"]))
        self.click_type_combo.setCurrentText(s["click_type"] if s["click_type"] in CLICK_TYPES else "Single click")
        self.button_combo.setCurrentText(s["button"])
        self.quick_button.setCurrentText(s["button"])
        self.mode_combo.setCurrentText(s["mode"])
        self.x_spin.setValue(int(s["x"]))
        self.y_spin.setValue(int(s["y"]))
        self.repeat_spin.setValue(max(1, int(s["repeat_count"])))
        self.unlimited_check.setChecked(bool(s["unlimited"]))
        self.repeat_spin.setEnabled(not self.unlimited_check.isChecked())
        self.delay_spin.setValue(int(s.get("delay_ms", 0)))
        self.hotkey_edit.setText(pretty_hotkey(s.get("hotkey", "<f6>")))
        self.point_hotkey_edit.setText(pretty_hotkey(s.get("point_hotkey", "<f7>")))
        self.theme_combo.setCurrentText(s.get("theme", "Dark"))
        self.always_top_check.setChecked(bool(s["always_on_top"]))
        self.protect_check.setChecked(bool(s["protect_window"]))
        self.minimize_check.setChecked(bool(s["minimize_on_start"]))
        self.trigger_type_combo.setCurrentText(
            s["trigger_type"] if s["trigger_type"] in TRIGGER_TYPES else TRIGGER_TYPES[0])
        self.trigger_mouse_combo.setCurrentText(
            s["trigger_mouse"] if s["trigger_mouse"] in TRIGGER_MOUSE else list(TRIGGER_MOUSE)[0])
        self.trigger_mode_combo.setCurrentText(
            s["trigger_mode"] if s["trigger_mode"] in TRIGGER_MODES else TRIGGER_MODES[0])
        self.record_hotkey_edit.setText(pretty_hotkey(s["record_hotkey"]))
        self.mark_hotkey_edit.setText(pretty_hotkey(s["mark_hotkey"]))
        self.play_hotkey_edit.setText(pretty_hotkey(s["play_hotkey"]))
        self.macro_mouse_check.setChecked(bool(s["macro_record_mouse"]))
        self.macro_keys_check.setChecked(bool(s["macro_record_keys"]))
        self.macro_speed_spin.setValue(float(s["macro_speed"]))
        self.macro_loop_check.setChecked(bool(s["macro_loop"]))
        self.macro_repeat_spin.setValue(max(1, int(s["macro_repeat"])))
        self.macro_repeat_spin.setEnabled(not self.macro_loop_check.isChecked())
        self.macro_pause_spin.setValue(int(s["macro_pause_ms"]))
        self.macro_delay_spin.setValue(int(s["macro_delay_ms"]))
        self.on_trigger_type_changed(self.trigger_type_combo.currentText())
        self.apply_window_flags()
        self.update_stats()

    def read_hotkey(self, edit, fallback_text, what):
        try:
            return normalize_hotkey(edit.text())
        except ValueError:
            edit.setText(fallback_text)
            QMessageBox.warning(self, "Invalid hotkey",
                                f"The {what} is not valid. Using {fallback_text} instead.\n"
                                "Examples: F6, F8, Ctrl+Shift+S")
            return normalize_hotkey(fallback_text)

    def collect_config(self):
        click_type = self.click_type_combo.currentText()
        cfg = {
            "interval_ms": self.interval_spin.value(),
            "button": self.button_combo.currentText(),
            "click_type": click_type,
            "burst": CLICK_TYPES.get(click_type, 1),
            "mode": self.mode_combo.currentText(),
            "x": self.x_spin.value(),
            "y": self.y_spin.value(),
            "repeat_count": self.repeat_spin.value(),
            "unlimited": self.unlimited_check.isChecked(),
            "delay_ms": self.delay_spin.value(),
            "hotkey": self.read_hotkey(self.hotkey_edit, "F6", "start/stop key"),
            "point_hotkey": self.read_hotkey(self.point_hotkey_edit, "F7", "save-position key"),
            "record_hotkey": self.read_hotkey(self.record_hotkey_edit, "F10", "record key"),
            "mark_hotkey": self.read_hotkey(self.mark_hotkey_edit, "F9", "mark key"),
            "play_hotkey": self.read_hotkey(self.play_hotkey_edit, "F8", "play key"),
            "macro_record_mouse": self.macro_mouse_check.isChecked(),
            "macro_record_keys": self.macro_keys_check.isChecked(),
            "macro_speed": self.macro_speed_spin.value(),
            "macro_loop": self.macro_loop_check.isChecked(),
            "macro_repeat": self.macro_repeat_spin.value(),
            "macro_pause_ms": self.macro_pause_spin.value(),
            "macro_delay_ms": self.macro_delay_spin.value(),
            "trigger_type": self.trigger_type_combo.currentText(),
            "trigger_mouse": self.trigger_mouse_combo.currentText(),
            "trigger_mode": self.trigger_mode_combo.currentText(),
            "theme": self.theme_combo.currentText(),
            "always_on_top": self.always_top_check.isChecked(),
            "protect_window": self.protect_check.isChecked(),
            "minimize_on_start": self.minimize_check.isChecked(),
        }
        if (cfg["trigger_type"] == "Mouse button" and cfg["button"] == "Middle"
                and TRIGGER_MOUSE.get(cfg["trigger_mouse"]) == "middle"):
            self.trigger_type_combo.setCurrentText("Keyboard key")
            cfg["trigger_type"] = "Keyboard key"
            QMessageBox.warning(self, "Trigger conflict",
                                "The middle mouse button is also the button being clicked, so it can't be the trigger. "
                                "Using the keyboard key instead. Pick a side button as trigger.")
        used = [cfg["point_hotkey"], cfg["record_hotkey"], cfg["mark_hotkey"], cfg["play_hotkey"]]
        if cfg["trigger_type"] == "Keyboard key":
            used.append(cfg["hotkey"])
        if len(set(used)) != len(used) and not self.warned_conflict:
            self.warned_conflict = True
            QMessageBox.warning(self, "Hotkey conflict",
                                "Two actions use the same key, so only one of them will work. "
                                "Defaults: F6 clicker, F7 save position, F8 play macro, F9 mark point, F10 record.")
        return cfg

    def persist_settings(self):
        self.settings = self.collect_config()
        self.save_json(SETTINGS_FILE, self.settings)
        self.restart_hotkey_listener()
        self.apply_window_flags()
        self.status_badge.setText("● SETTINGS SAVED")
        self.update_stats()

    def sync_quick_interval(self, value):
        self.interval_spin.setValue(value)
        self.update_stats()

    def sync_main_interval(self, value):
        self.quick_interval.blockSignals(True)
        self.quick_interval.setValue(value)
        self.quick_interval.blockSignals(False)
        self.update_stats()

    def sync_quick_button(self, value):
        self.button_combo.setCurrentText(value)

    def sync_main_button(self, value):
        self.quick_button.blockSignals(True)
        self.quick_button.setCurrentText(value)
        self.quick_button.blockSignals(False)

    def update_stats(self):
        if not hasattr(self, "stat_interval") or not hasattr(self, "speed_hint"):
            return
        interval = self.interval_spin.value()
        burst = CLICK_TYPES.get(self.click_type_combo.currentText(), 1)
        self.stat_interval.value_label.setText("Max speed" if interval == 0 else f"{interval:g} ms")
        if self.trigger_type_combo.currentText() == "Mouse button":
            self.stat_hotkey.value_label.setText(
                TRIGGER_MOUSE_SHORT.get(self.trigger_mouse_combo.currentText(), "Mouse"))
        else:
            self.stat_hotkey.value_label.setText(self.hotkey_edit.text().upper())
        self.stat_clicks.value_label.setText(str(self.total_clicks))
        self.points_hint.setText(
            f"Move the mouse to your target and press {self.point_hotkey_edit.text().upper()} "
            "(works while another program is in front), or double-click a saved position to use it as click target.")
        if interval == 0:
            text = "Max speed: clicks as fast as your PC can send them (uses one CPU core)."
        else:
            rate = burst * 1000.0 / interval
            text = f"≈ {rate:,.0f} clicks per second."
            if interval < 3:
                text += " Below 3 ms ClickPilot uses one CPU core to stay accurate."
        if interval < 10:
            text += " Many programs and games cannot register clicks this fast."
        self.speed_hint.setText(text)

    def update_state(self, state):
        self.status_badge.setText("● " + state.upper())
        if hasattr(self, "stat_status"):
            self.stat_status.value_label.setText(state)
        self.dashboard_start.setEnabled(not self.running)
        self.start_btn.setEnabled(not self.running)
        self.pause_btn.setEnabled(self.running)
        self.pause_btn.setText("▶  Resume" if state == "Paused" else "Ⅱ  Pause")
        self.update_macro_ui()

    def compute_guard(self):
        if self.isMinimized() or not self.isVisible():
            return None
        dpr = self.devicePixelRatioF()
        g = self.frameGeometry()
        return (int(g.x() * dpr), int(g.y() * dpr), int(g.width() * dpr), int(g.height() * dpr))

    def update_guard(self):
        self.guard_cache = self.compute_guard()
        for w in (self.worker, self.player):
            if w is not None:
                w.guard_rect = self.guard_cache

    def start_clicking(self):
        if not PYNPUT_OK:
            QMessageBox.critical(self, "Missing dependency", "Install requirements using install.bat first.")
            return
        if self.running or self.playing or self.recording:
            return
        self.persist_settings()
        config = self.collect_config()
        self.total_clicks = 0
        self.stat_clicks.value_label.setText("0")
        self.stat_cps.value_label.setText("0")
        self.run_started = time.perf_counter() + config["delay_ms"] / 1000.0
        self.worker = ClickWorker(config)
        self.worker.guard_rect = self.compute_guard()
        self.worker.status.connect(self.update_state)
        self.worker.count_changed.connect(self.on_count)
        self.worker.finished_reason.connect(self.on_worker_finished)
        self.worker.finished.connect(self.on_thread_finished)
        self.running = True
        self.update_state("Starting")
        self.worker.start()
        if config["minimize_on_start"]:
            self.minimized_by_run = True
            self.showMinimized()

    @Slot()
    def toggle_from_hotkey(self):
        if self.running:
            self.stop_clicking()
        else:
            self.start_clicking()

    def stop_clicking(self):
        if self.playing:
            self.stop_playback()
        if self.running and self.worker:
            self.worker.stop()
            self.status_badge.setText("● STOPPING…")
        elif not self.playing:
            self.update_state("Ready")

    def pause_clicking(self):
        if self.running and self.worker:
            self.worker.toggle_pause()

    def on_count(self, count):
        self.total_clicks = count
        self.stat_clicks.value_label.setText(f"{count:,}")
        elapsed = time.perf_counter() - self.run_started
        if elapsed > 0.2:
            self.stat_cps.value_label.setText(f"{count / elapsed:,.0f}")

    def on_worker_finished(self, reason):
        self.last_reason = reason

    def on_thread_finished(self):
        worker = self.worker
        if worker is not None:
            worker.wait()
        self.worker = None
        self.running = False
        self.update_state(self.last_reason)
        if self.minimized_by_run:
            self.minimized_by_run = False
            self.showNormal()
            self.activateWindow()

    def capture_position(self):
        if not PYNPUT_OK or self.capture_timer is not None:
            return
        self.capture_left = 3
        self.pick_position_btn.setEnabled(False)
        self.pick_position_btn.setText(f"Move the mouse to the target… {self.capture_left}")
        self.capture_timer = QTimer(self)
        self.capture_timer.timeout.connect(self.capture_tick)
        self.capture_timer.start(1000)

    def capture_tick(self):
        self.capture_left -= 1
        if self.capture_left > 0:
            self.pick_position_btn.setText(f"Move the mouse to the target… {self.capture_left}")
            return
        self.capture_timer.stop()
        self.capture_timer = None
        x, y = MouseController().position
        self.x_spin.setValue(int(x))
        self.y_spin.setValue(int(y))
        self.pick_position_btn.setText("Capture current mouse position")
        self.pick_position_btn.setEnabled(True)

    def refresh_profiles(self):
        if not hasattr(self, "profile_list"):
            return
        self.profile_list.clear()
        for name in sorted(self.profiles.keys()):
            self.profile_list.addItem(QListWidgetItem(name))

    def load_selected_profile(self):
        item = self.profile_list.currentItem()
        if not item:
            return
        profile = self.profiles.get(item.text())
        if profile:
            merged = {**self.collect_config(), **{k: v for k, v in profile.items() if k in PROFILE_KEYS}}
            self.settings = {**DEFAULTS, **merged}
            self.load_settings_into_ui()
            self.persist_settings()
            self.status_badge.setText("● PROFILE LOADED")

    def save_profile_as(self):
        name, ok = QInputDialog.getText(self, "Save profile", "Profile name:")
        if not ok or not name.strip():
            return
        config = self.collect_config()
        self.profiles[name.strip()] = {k: config[k] for k in PROFILE_KEYS}
        self.save_json(PROFILES_FILE, self.profiles)
        self.refresh_profiles()

    def delete_profile(self):
        item = self.profile_list.currentItem()
        if not item:
            return
        name = item.text()
        if name == "Default":
            QMessageBox.information(self, "Default profile", "The Default profile cannot be deleted.")
            return
        self.profiles.pop(name, None)
        self.save_json(PROFILES_FILE, self.profiles)
        self.refresh_profiles()

    def change_theme(self, value):
        self.settings["theme"] = value
        self.apply_theme()

    def start_hotkey_listener(self):
        if not PYNPUT_OK:
            return
        self.restart_hotkey_listener()

    def restart_hotkey_listener(self):
        if not PYNPUT_OK:
            return
        cfg = self.collect_config()
        hotkey, point_hotkey = cfg["hotkey"], cfg["point_hotkey"]
        use_mouse = cfg["trigger_type"] == "Mouse button"
        wanted = (hotkey, point_hotkey, cfg["record_hotkey"], cfg["mark_hotkey"], cfg["play_hotkey"],
                  cfg["trigger_type"], cfg["trigger_mouse"], cfg["trigger_mode"])
        if wanted == self.active_hotkeys:
            return
        for listener in (self.hotkey_listener, self.mouse_trigger_listener):
            if listener:
                try:
                    listener.stop()
                except Exception:
                    pass
        self.hotkey_listener = None
        self.mouse_trigger_listener = None
        self.active_hotkeys = None

        bridge_signals = self.hotkey_bridge
        bindings = {}
        if not use_mouse:
            bindings.setdefault(hotkey, bridge_signals.toggle_requested.emit)
        bindings.setdefault(point_hotkey, bridge_signals.point_requested.emit)
        bindings.setdefault(cfg["play_hotkey"], bridge_signals.play_requested.emit)
        bindings.setdefault(cfg["mark_hotkey"], bridge_signals.mark_requested.emit)
        bindings.setdefault(cfg["record_hotkey"], bridge_signals.record_requested.emit)
        try:
            self.hotkey_listener = GlobalHotKeys(bindings)
            self.hotkey_listener.start()
            if use_mouse:
                wanted_button = TRIGGER_MOUSE.get(cfg["trigger_mouse"], "middle")
                hold = cfg["trigger_mode"] == TRIGGER_MODES[1]
                bridge = self.hotkey_bridge

                def on_click(x, y, button, pressed):
                    if getattr(button, "name", None) != wanted_button:
                        return
                    if pressed:
                        bridge.trigger_pressed.emit()
                    elif hold:
                        bridge.trigger_released.emit()

                self.mouse_trigger_listener = MouseListener(on_click=on_click)
                self.mouse_trigger_listener.start()
            self.active_hotkeys = wanted
        except Exception:
            self.active_hotkeys = None
            self.status_badge.setText("● HOTKEY ERROR")

    def closeEvent(self, event):
        self.stop_tracker()
        self.stop_key_tracking()
        if self.recording:
            self.stop_recording()
        if self.player and self.player.isRunning():
            self.player.stop()
            self.player.wait(1500)
        try:
            self.persist_settings()
        except Exception:
            pass
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(1500)
        for listener in (self.hotkey_listener, self.mouse_trigger_listener):
            if listener:
                try:
                    listener.stop()
                except Exception:
                    pass
        event.accept()

def main():
    if sys.platform == "win32":
        try:  # own taskbar identity, so Windows shows the ClickPilot icon instead of Python's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClickPilot.AutoClicker")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Segoe UI", 10))
    icon_file = resource_path("assets/icon.png")
    if icon_file.exists():
        app.setWindowIcon(QIcon(str(icon_file)))
    window = ClickPilotWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
