#!/usr/bin/env python3
import argparse
import ctypes
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import messagebox, ttk

try:
    from pynput import keyboard, mouse
except ImportError:
    print("Missing dependency: pynput")
    print("Install it with: python -m pip install -r requirements.txt")
    sys.exit(1)


DEFAULT_PORT = "50505"
MAX_CLIPBOARD_BYTES = 1024 * 1024
# A JSON-escaped byte can occupy up to six characters on the wire.
MAX_EVENT_CHARS = MAX_CLIPBOARD_BYTES * 6 + 128


def safe_key(name):
    return getattr(keyboard.Key, name, None)


SPECIAL_KEY_NAMES = (
    "alt",
    "alt_l",
    "alt_r",
    "backspace",
    "caps_lock",
    "cmd",
    "cmd_l",
    "cmd_r",
    "ctrl",
    "ctrl_l",
    "ctrl_r",
    "delete",
    "down",
    "end",
    "enter",
    "esc",
    "f1",
    "f2",
    "f3",
    "f4",
    "f5",
    "f6",
    "f7",
    "f8",
    "f9",
    "f10",
    "f11",
    "f12",
    "home",
    "insert",
    "left",
    "menu",
    "num_lock",
    "page_down",
    "page_up",
    "pause",
    "print_screen",
    "right",
    "scroll_lock",
    "shift",
    "shift_l",
    "shift_r",
    "space",
    "tab",
    "up",
)

SPECIAL_KEYS = {
    name: key
    for name in SPECIAL_KEY_NAMES
    for key in (safe_key(name),)
    if key is not None
}

MAC_TO_WINDOWS_KEY = {
    "cmd": "ctrl",
    "cmd_l": "ctrl_l",
    "cmd_r": "ctrl_r",
}

WIN32_SPECIAL_KEYS = {
    "alt": 0x12,
    "alt_l": 0xA4,
    "alt_r": 0xA5,
    "backspace": 0x08,
    "caps_lock": 0x14,
    "cmd": 0x11,
    "cmd_l": 0xA2,
    "cmd_r": 0xA3,
    "ctrl": 0x11,
    "ctrl_l": 0xA2,
    "ctrl_r": 0xA3,
    "delete": 0x2E,
    "down": 0x28,
    "end": 0x23,
    "enter": 0x0D,
    "esc": 0x1B,
    "home": 0x24,
    "insert": 0x2D,
    "left": 0x25,
    "menu": 0x5D,
    "num_lock": 0x90,
    "page_down": 0x22,
    "page_up": 0x21,
    "pause": 0x13,
    "print_screen": 0x2C,
    "right": 0x27,
    "scroll_lock": 0x91,
    "shift": 0x10,
    "shift_l": 0xA0,
    "shift_r": 0xA1,
    "space": 0x20,
    "tab": 0x09,
    "up": 0x26,
}
WIN32_SPECIAL_KEYS.update({f"f{number}": 0x6F + number for number in range(1, 13)})

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
WHEEL_DELTA = 120
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

WIN32_MOUSE_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
    "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
}


if sys.platform == "win32":
    ULONG_PTR = wintypes.WPARAM

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = (
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = (
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = (
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        )

    class INPUT_UNION(ctypes.Union):
        _fields_ = (
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        )

    class INPUT(ctypes.Structure):
        _anonymous_ = ("value",)
        _fields_ = (("type", wintypes.DWORD), ("value", INPUT_UNION))

    INPUT_SIZE = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28


class NativeKeyboard:
    def __init__(self):
        if ctypes.sizeof(INPUT) != INPUT_SIZE:
            raise RuntimeError(
                f"Invalid Win32 INPUT size: {ctypes.sizeof(INPUT)} (expected {INPUT_SIZE})."
            )
        self.user32 = ctypes.windll.user32
        self.user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
        self.user32.VkKeyScanW.restype = ctypes.c_short

    def send_input(self, vk=0, scan=0, flags=0):
        event = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, scan, flags, 0, 0))
        if self.user32.SendInput(1, ctypes.byref(event), INPUT_SIZE) != 1:
            raise ctypes.WinError()

    def payload_identity(self, payload):
        if payload.get("type") == "special":
            vk = WIN32_SPECIAL_KEYS.get(payload.get("name"))
            return ("vk", vk) if vk is not None else None

        if payload.get("type") != "char":
            return None
        char = payload.get("char")
        if not isinstance(char, str) or not char:
            return None
        if len(char) == 1 and ord(char) < 128:
            mapped = self.user32.VkKeyScanW(char)
            if mapped != -1:
                return "vk", mapped & 0xFF
        units = tuple(
            int.from_bytes(encoded[index:index + 2], "little")
            for encoded in (char.encode("utf-16-le", errors="surrogatepass"),)
            for index in range(0, len(encoded), 2)
        )
        return "unicode", units

    def emit(self, identity, pressed):
        kind, value = identity
        key_up = 0 if pressed else KEYEVENTF_KEYUP
        if kind == "vk":
            self.send_input(vk=value, flags=key_up)
            return
        units = value if pressed else reversed(value)
        for unit in units:
            self.send_input(scan=unit, flags=KEYEVENTF_UNICODE | key_up)


class NativeMouse:
    def __init__(self):
        if ctypes.sizeof(INPUT) != INPUT_SIZE:
            raise RuntimeError(
                f"Invalid Win32 INPUT size: {ctypes.sizeof(INPUT)} (expected {INPUT_SIZE})."
            )
        self.user32 = ctypes.windll.user32
        self.user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
        self.user32.SetCursorPos.restype = wintypes.BOOL

    def send_input(self, flags, mouse_data=0):
        event = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(0, 0, mouse_data & 0xFFFFFFFF, flags, 0, 0),
        )
        if self.user32.SendInput(1, ctypes.byref(event), INPUT_SIZE) != 1:
            raise ctypes.WinError()

    def set_position(self, x, y):
        if not self.user32.SetCursorPos(int(x), int(y)):
            raise ctypes.WinError()

    def button(self, name, pressed):
        down, up, mouse_data = WIN32_MOUSE_BUTTONS.get(name, WIN32_MOUSE_BUTTONS["left"])
        self.send_input(down if pressed else up, mouse_data)

    def scroll(self, dx, dy):
        if dy:
            self.send_input(MOUSEEVENTF_WHEEL, int(dy) * WHEEL_DELTA)
        if dx:
            self.send_input(MOUSEEVENTF_HWHEEL, int(dx) * WHEEL_DELTA)


def set_windows_clipboard(text):
    if sys.platform != "win32":
        raise OSError("Windows clipboard is only available on Windows.")

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    user32.SetClipboardData.restype = wintypes.HANDLE

    encoded = text.encode("utf-16-le") + b"\0\0"
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not handle:
        raise ctypes.WinError()
    clipboard_open = False
    try:
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise ctypes.WinError()
        try:
            ctypes.memmove(pointer, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(handle)

        for _ in range(10):
            if user32.OpenClipboard(None):
                clipboard_open = True
                break
            time.sleep(0.01)
        if not clipboard_open:
            raise ctypes.WinError()
        if not user32.EmptyClipboard():
            raise ctypes.WinError()
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            raise ctypes.WinError()
        handle = None
    finally:
        if clipboard_open:
            user32.CloseClipboard()
        if handle:
            kernel32.GlobalFree(handle)


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def payload_to_key(payload):
    if payload.get("type") == "char":
        char = payload.get("char")
        if char is not None:
            return keyboard.KeyCode.from_char(char)

        vk = payload.get("vk")
        if vk is not None:
            return keyboard.KeyCode.from_vk(vk)

    if payload.get("type") == "special":
        name = MAC_TO_WINDOWS_KEY.get(payload.get("name"), payload.get("name"))
        return SPECIAL_KEYS.get(name)

    return None


def get_screen_size():
    root = tk.Tk()
    root.withdraw()
    width = root.winfo_screenwidth()
    height = root.winfo_screenheight()
    root.destroy()
    return max(width, 1), max(height, 1)


def payload_to_button(name):
    return getattr(mouse.Button, name or "left", mouse.Button.left)


class JsonLineReader:
    def __init__(self, sock):
        self.sock = sock
        self.file = sock.makefile("r", encoding="utf-8", newline="\n")

    def read(self):
        line = self.file.readline(MAX_EVENT_CHARS + 1)
        if not line:
            return None
        if len(line) > MAX_EVENT_CHARS:
            raise ValueError("Event exceeds the maximum size.")
        return json.loads(line)

    def close(self):
        try:
            self.file.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class WindowsReceiver:
    def __init__(self, host, port):
        self.host = host
        self.port = int(port)
        self.native_keyboard = None
        if sys.platform == "win32":
            try:
                self.native_keyboard = NativeKeyboard()
            except Exception as exc:
                print(f"Native keyboard unavailable; using pynput fallback: {exc}", flush=True)
        self.native_mouse = None
        if sys.platform == "win32":
            try:
                self.native_mouse = NativeMouse()
            except Exception as exc:
                print(f"Native mouse unavailable; using pynput fallback: {exc}", flush=True)
        self.keyboard_controller = None if self.native_keyboard else keyboard.Controller()
        self.mouse_controller = None if self.native_mouse else mouse.Controller()
        self.pressed_keys = set()
        self.pressed_buttons = set()
        self.screen_width, self.screen_height = get_screen_size()

    def release_all(self):
        for key in list(self.pressed_keys):
            try:
                if self.native_keyboard:
                    self.native_keyboard.emit(key, False)
                else:
                    self.keyboard_controller.release(key)
            except Exception:
                pass
            self.pressed_keys.discard(key)

        for button in list(self.pressed_buttons):
            try:
                if self.native_mouse:
                    self.native_mouse.button(button, False)
                else:
                    self.mouse_controller.release(button)
            except Exception:
                pass
            self.pressed_buttons.discard(button)

    def handle_event(self, event):
        if not isinstance(event, dict):
            return
        device = event.get("device", "keyboard")
        if device == "mouse":
            self.handle_mouse_event(event)
        elif device == "keyboard":
            self.handle_keyboard_event(event)
        elif device == "clipboard" and event.get("action") == "set_text":
            self.set_clipboard_text(event.get("text"))

    def set_clipboard_text(self, text):
        if not isinstance(text, str) or not text or "\0" in text:
            return
        try:
            if len(text.encode("utf-8")) > MAX_CLIPBOARD_BYTES:
                return
            windows_text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
            set_windows_clipboard(windows_text)
        except (OSError, UnicodeError):
            print("Could not update the Windows clipboard. Try the hotkey again.", flush=True)
            return

        print("Windows clipboard updated.", flush=True)

    def handle_keyboard_event(self, event):
        payload = event.get("key", {})
        key = self.native_keyboard.payload_identity(payload) if self.native_keyboard else payload_to_key(payload)
        if key is None:
            return

        action = event.get("action")
        try:
            if action == "press":
                if self.native_keyboard:
                    self.native_keyboard.emit(key, True)
                else:
                    self.keyboard_controller.press(key)
                self.pressed_keys.add(key)
            elif action == "release":
                if self.native_keyboard:
                    self.native_keyboard.emit(key, False)
                else:
                    self.keyboard_controller.release(key)
                self.pressed_keys.discard(key)
        except Exception as exc:
            print(f"Could not replay key {event}: {exc}", flush=True)

    def handle_mouse_event(self, event):
        action = event.get("action")
        try:
            if action in {"move", "press", "release"} or (
                action == "scroll" and "x_ratio" in event and "y_ratio" in event
            ):
                x_ratio = float(event.get("x_ratio", 0.0))
                y_ratio = float(event.get("y_ratio", 0.0))
                x = round(max(0.0, min(1.0, x_ratio)) * (self.screen_width - 1))
                y = round(max(0.0, min(1.0, y_ratio)) * (self.screen_height - 1))
                if self.native_mouse:
                    self.native_mouse.set_position(x, y)
                else:
                    self.mouse_controller.position = (x, y)

            if action == "press":
                button = event.get("button") or "left"
                if self.native_mouse:
                    self.native_mouse.button(button, True)
                else:
                    button = payload_to_button(button)
                    self.mouse_controller.press(button)
                self.pressed_buttons.add(button)
            elif action == "release":
                button = event.get("button") or "left"
                if self.native_mouse:
                    self.native_mouse.button(button, False)
                else:
                    button = payload_to_button(button)
                    self.mouse_controller.release(button)
                self.pressed_buttons.discard(button)
            elif action == "scroll":
                dx = int(event.get("dx", 0))
                dy = int(event.get("dy", 0))
                if self.native_mouse:
                    self.native_mouse.scroll(dx, dy)
                else:
                    self.mouse_controller.scroll(dx, dy)
        except Exception as exc:
            print(f"Could not replay mouse event {event}: {exc}", flush=True)

    def serve_client(self, conn, address):
        print(f"Mac connected from {address[0]}:{address[1]}", flush=True)
        reader = JsonLineReader(conn)
        try:
            while True:
                event = reader.read()
                if event is None:
                    break
                self.handle_event(event)
        except (OSError, ValueError) as exc:
            print(f"Client disconnected: {exc}", flush=True)
        finally:
            self.release_all()
            reader.close()
            print("Mac disconnected. Waiting for another connection...", flush=True)

    def run(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, self.port))
            server.listen(1)
            print(f"Listening on {self.host}:{self.port}", flush=True)
            print(f"This PC IP: {get_lan_ip()}", flush=True)
            print(f"Screen size: {self.screen_width}x{self.screen_height}", flush=True)
            print("Run mac.py on the Mac and connect to this IP.", flush=True)

            while True:
                conn, address = server.accept()
                self.serve_client(conn, address)


class WindowsGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CarrotKeyboard Windows")
        self.geometry("560x390")
        self.minsize(520, 360)

        self.process = None
        self.output_queue = queue.Queue()
        self.port_var = tk.StringVar(value=DEFAULT_PORT)
        self.ip_var = tk.StringVar(value=get_lan_ip())
        self.status_var = tk.StringVar(value="Stopped")

        self.create_widgets()
        self.after(100, self.drain_output)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def create_widgets(self):
        style = ttk.Style(self)
        style.configure("Action.TButton", font=("TkDefaultFont", 14, "bold"), padding=(18, 12))
        style.configure("SecondaryAction.TButton", font=("TkDefaultFont", 12), padding=(14, 10))

        root = ttk.Frame(self, padding=16)
        root.pack(fill="both", expand=True)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(5, weight=1)

        ttk.Label(root, text="CarrotKeyboard Windows", font=("TkDefaultFont", 18, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(root, text="Receive keyboard and mouse input from the Mac.").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(2, 14)
        )

        ttk.Label(root, text="This PC IP").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(root, textvariable=self.ip_var, state="readonly").grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=4
        )

        ttk.Label(root, text="Port").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(root, textvariable=self.port_var, width=10).grid(
            row=3, column=1, sticky="w", pady=4
        )

        ttk.Label(root, textvariable=self.status_var).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(8, 8)
        )

        self.log_text = tk.Text(root, height=9, wrap="word", state="disabled")
        self.log_text.grid(row=5, column=0, columnspan=3, sticky="nsew")

        buttons = ttk.Frame(root)
        buttons.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        buttons.columnconfigure(0, weight=1)
        self.toggle_button = ttk.Button(buttons, text="▶ Start", command=self.toggle, style="Action.TButton")
        self.toggle_button.grid(row=0, column=1)
        ttk.Button(buttons, text="⌫ Clear Log", command=self.clear_log, style="SecondaryAction.TButton").grid(
            row=0, column=2, padx=(10, 0)
        )

    def build_command(self):
        port = self.port_var.get().strip()
        if not port.isdigit():
            raise ValueError("Port must be a number.")
        return [sys.executable, "-u", os.path.abspath(__file__), "--receive", "--port", port]

    def toggle(self):
        if self.process and self.process.poll() is None:
            self.stop_process()
            return

        try:
            command = self.build_command()
        except ValueError as exc:
            messagebox.showerror("CarrotKeyboard Windows", str(exc))
            return

        self.append_log("$ " + " ".join(command))
        self.process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self.read_process_output, args=(self.process,), daemon=True).start()
        self.status_var.set("Running")
        self.toggle_button.configure(text="■ Stop")

    def stop_process(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None
        self.status_var.set("Stopped")
        self.toggle_button.configure(text="▶ Start")
        self.append_log("Stopped.")

    def read_process_output(self, process):
        if not process.stdout:
            return
        for line in process.stdout:
            self.output_queue.put(line.rstrip())
        code = process.wait()
        self.output_queue.put(f"Process exited with code {code}.")

    def drain_output(self):
        while True:
            try:
                line = self.output_queue.get_nowait()
            except queue.Empty:
                break
            self.append_log(line)
            if line.startswith("Process exited"):
                self.process = None
                self.status_var.set("Stopped")
                self.toggle_button.configure(text="▶ Start")
        self.after(100, self.drain_output)

    def append_log(self, line):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def on_close(self):
        self.stop_process()
        self.destroy()


def parse_args():
    parser = argparse.ArgumentParser(description="Windows receiver for CarrotKeyboard.")
    parser.add_argument("--receive", action="store_true", help="Run receiver without GUI.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", default=DEFAULT_PORT)
    return parser.parse_args()


def main():
    args = parse_args()
    if args.receive:
        WindowsReceiver(args.host, args.port).run()
        return

    WindowsGui().mainloop()


if __name__ == "__main__":
    main()
