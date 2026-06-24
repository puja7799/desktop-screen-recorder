"""
Screen Recorder - Enhanced with Region Selection + Auto Taskbar Exclusion
"""

import tkinter as tk
from tkinter import filedialog, messagebox
import threading
import time
import os
import wave
import subprocess
import shutil
import ctypes
import atexit
from datetime import datetime
from pathlib import Path

try:
    import cv2
    import numpy as np
    import pyautogui
    import pyaudio
    import imageio
    from imageio_ffmpeg import get_ffmpeg_exe
    DEPS_OK = True
except ImportError as e:
    DEPS_OK = False
    MISSING_DEP = str(e)

try:
    import soundcard as sc
    SOUNDCARD_OK = True
except ImportError as e:
    SOUNDCARD_OK = False
    SOUNDCARD_MISSING = str(e)

# 'keyboard' is optional — only needed for the global stop hotkey that lets
# you stop recording while the app window is minimized/hidden.
try:
    import keyboard
    HOTKEY_OK = True
except ImportError:
    HOTKEY_OK = False

# ── Constants ──────────────────────────────────────────────────────────────────
FPS            = 20
AUDIO_RATE     = 44100
AUDIO_CHANNELS = 1
AUDIO_CHUNK    = 1024
AUDIO_FORMAT   = pyaudio.paInt16 if DEPS_OK else None

DARK_BG  = "#0f0f13"
PANEL_BG = "#1a1a22"
ACCENT   = "#7c5cfc"
TEXT     = "#e8e6f0"
TEXT_DIM = "#7a788a"
SUCCESS  = "#4caf82"
DANGER   = "#fc5c7d"
BORDER   = "#2e2c3e"
YELLOW   = "#f0b429"

# Global hotkeys — only active while the app window is minimized/hidden
# during recording (requires the optional 'keyboard' package).
STOP_HOTKEY  = "ctrl+alt+s"
PAUSE_HOTKEY = "ctrl+alt+p"


# ── Get screen work area (no taskbar) ─────────────────────────────────────────
def get_work_area():
    try:
        SPI_GETWORKAREA = 48
        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
        rect = RECT()
        ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        x = int(rect.left)
        y = int(rect.top)
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        w -= w % 2  # H.264 requires even dimensions
        h -= h % 2
        print(f"[WorkArea] x={x} y={y} w={w} h={h}")
        return (x, y, w, h)
    except Exception as e:
        print(f"[WorkArea] Failed: {e}")
        sw, sh = pyautogui.size()
        sw -= sw % 2
        sh -= sh % 2
        return (0, 0, sw, sh)


# ── Real OS-level taskbar hide/show (works for any capture mode) ──────────────
SW_HIDE = 0
SW_SHOW = 5

def _find_taskbar_handles():
    """Returns a list of HWNDs for the main taskbar + any secondary
    taskbars (one per monitor on multi-monitor setups)."""
    handles = []
    try:
        user32 = ctypes.windll.user32
        main_hwnd = user32.FindWindowW("Shell_TrayWnd", None)
        if main_hwnd:
            handles.append(main_hwnd)
        # Secondary taskbars on other monitors
        hwnd = user32.FindWindowW("Shell_SecondaryTrayWnd", None)
        while hwnd:
            handles.append(hwnd)
            hwnd = user32.FindWindowExW(None, hwnd, "Shell_SecondaryTrayWnd", None)
    except Exception as e:
        print(f"[Taskbar] Could not locate taskbar handles: {e}")
    return handles


def hide_taskbar():
    """Hides the Windows taskbar (all monitors). Returns True if it
    successfully hid at least one taskbar window."""
    handles = _find_taskbar_handles()
    hidden_any = False
    for hwnd in handles:
        try:
            ctypes.windll.user32.ShowWindow(hwnd, SW_HIDE)
            hidden_any = True
        except Exception as e:
            print(f"[Taskbar] Failed to hide handle {hwnd}: {e}")
    print(f"[Taskbar] Hidden: {hidden_any} ({len(handles)} taskbar window(s) found)")
    return hidden_any


def show_taskbar():
    """Restores the Windows taskbar (all monitors)."""
    handles = _find_taskbar_handles()
    for hwnd in handles:
        try:
            ctypes.windll.user32.ShowWindow(hwnd, SW_SHOW)
        except Exception as e:
            print(f"[Taskbar] Failed to restore handle {hwnd}: {e}")
    print(f"[Taskbar] Restored ({len(handles)} taskbar window(s))")


# Safety net: no matter how the app exits (crash, force-close, Ctrl+C),
# make sure the user's taskbar never stays hidden.
atexit.register(show_taskbar)


# ── Exclude a window from screen capture (Windows 10 2004+) ───────────────────
# Lets the floating mini-control stay visible to the user but invisible
# to BitBlt/PrintWindow/DXGI screenshots — so it never ends up in the video.
WDA_NONE               = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11

def exclude_window_from_capture(hwnd):
    try:
        ok = ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        print(f"[Capture] Exclude-from-capture on hwnd {hwnd}: {bool(ok)}")
        return bool(ok)
    except Exception as e:
        print(f"[Capture] SetWindowDisplayAffinity unavailable: {e}")
        return False


# ── Region Selector Overlay ────────────────────────────────────────────────────
class RegionSelector(tk.Toplevel):
    def __init__(self, master, callback):
        super().__init__(master)
        self.callback = callback
        self.start_x = self.start_y = 0
        self.rect = None

        self.attributes("-fullscreen", True)
        self.attributes("-alpha", 0.35)
        self.attributes("-topmost", True)
        self.configure(bg="#000010")
        self.overrideredirect(True)

        self.canvas = tk.Canvas(self, cursor="crosshair",
                                bg="#000010", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            self.winfo_screenwidth() // 2, 40,
            text="Click and drag to select region  •  Esc to cancel",
            fill="white", font=("Helvetica", 14, "bold")
        )
        self.canvas.bind("<ButtonPress-1>",   self._on_press)
        self.canvas.bind("<B1-Motion>",       self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Escape>", lambda e: self._cancel())

    def _on_press(self, e):
        self.start_x, self.start_y = e.x, e.y
        if self.rect:
            self.canvas.delete(self.rect)

    def _on_drag(self, e):
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(
            self.start_x, self.start_y, e.x, e.y,
            outline="#7c5cfc", width=2, fill="#7c5cfc", stipple="gray25"
        )

    def _on_release(self, e):
        x1 = min(self.start_x, e.x)
        y1 = min(self.start_y, e.y)
        x2 = max(self.start_x, e.x)
        y2 = max(self.start_y, e.y)
        self.destroy()
        w, h = x2 - x1, y2 - y1
        if w > 20 and h > 20:
            # H.264 requires even width/height — trim 1px if odd
            w -= w % 2
            h -= h % 2
            self.callback((x1, y1, w, h))
        else:
            self.callback(None)

    def _cancel(self):
        self.destroy()
        self.callback(None)


# ── Floating Mini-Control (shown while the main window is hidden) ─────────────
class FloatingControl(tk.Toplevel):
    """A tiny always-on-top pill with a timer, Pause, and Stop button.
    Shown while recording so the user still has controls even though the
    full settings window is hidden (so it doesn't end up in the recording).
    On Windows 10 2004+ this control excludes itself from screen capture,
    so it stays invisible in the video too, even though you can see/click it."""

    def __init__(self, master, on_pause, on_stop):
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.94)
        except Exception:
            pass
        self.configure(bg=PANEL_BG, highlightbackground=ACCENT, highlightthickness=1)

        sw = self.winfo_screenwidth()
        self.geometry(f"250x56+{sw - 270}+20")

        row = tk.Frame(self, bg=PANEL_BG)
        row.pack(fill="both", expand=True, padx=10, pady=8)

        tk.Label(row, text="●", fg=DANGER, bg=PANEL_BG, font=("Helvetica", 14)).pack(side="left")
        self.timer_lbl = tk.Label(row, text="00:00:00", bg=PANEL_BG, fg=TEXT,
                                   font=("Courier", 13, "bold"))
        self.timer_lbl.pack(side="left", padx=(6, 10))

        self.pause_btn = tk.Button(row, text="⏸", command=on_pause, bg=PANEL_BG, fg=TEXT,
                                    relief="flat", font=("Helvetica", 12), width=3,
                                    cursor="hand2", activebackground=ACCENT)
        self.pause_btn.pack(side="left", padx=2)

        stop_btn = tk.Button(row, text="⏹", command=on_stop, bg=DANGER, fg=TEXT,
                              relief="flat", font=("Helvetica", 12), width=3,
                              cursor="hand2", activebackground=DANGER)
        stop_btn.pack(side="left", padx=2)

        # Draggable — click and drag anywhere on the bar to reposition it
        for widget in (self, row):
            widget.bind("<ButtonPress-1>", self._start_move)
            widget.bind("<B1-Motion>", self._do_move)

        # Best-effort: hide this control from the screenshot itself
        self.update_idletasks()
        try:
            hwnd = self.winfo_id()
            exclude_window_from_capture(hwnd)
        except Exception as e:
            print(f"[FloatingControl] Could not self-exclude from capture: {e}")

    def _start_move(self, e):
        self._dx, self._dy = e.x, e.y

    def _do_move(self, e):
        x = self.winfo_pointerx() - self._dx
        y = self.winfo_pointery() - self._dy
        self.geometry(f"+{x}+{y}")

    def set_time(self, text):
        self.timer_lbl.config(text=text)

    def set_paused(self, paused):
        self.pause_btn.config(text="▶" if paused else "⏸")


# ── Recorder Core ──────────────────────────────────────────────────────────────
class ScreenRecorder:
    def __init__(self):
        self.recording          = False
        self.paused             = False
        self._video_frames      = []
        self._audio_frames      = []     # microphone
        self._sys_audio_frames  = []     # system / speaker output (loopback)
        self._threads           = []
        self._lock               = threading.Lock()
        self._audio              = None
        self._stream              = None
        self.output_path          = None
        self.region               = None
        self._taskbar_hidden      = False

    def start(self, output_path, record_audio=True, record_system_audio=False,
              region=None, hide_taskbar_os=False):
        self.output_path       = output_path
        self.region             = region
        self.recording          = True
        self.paused             = False
        self._video_frames      = []
        self._audio_frames      = []
        self._sys_audio_frames  = []

        # Real OS-level taskbar hide — works regardless of capture mode
        # (full screen OR a manually-drawn region that overlaps the taskbar)
        self._taskbar_hidden = False
        if hide_taskbar_os:
            self._taskbar_hidden = hide_taskbar()
            if self._taskbar_hidden:
                time.sleep(0.15)  # give the OS a moment to actually repaint

        t_video = threading.Thread(target=self._capture_video, daemon=True)
        self._threads = [t_video]
        t_video.start()

        if record_audio:
            t_audio = threading.Thread(target=self._capture_audio, daemon=True)
            self._threads.append(t_audio)
            t_audio.start()

        if record_system_audio and SOUNDCARD_OK:
            t_sys = threading.Thread(target=self._capture_system_audio, daemon=True)
            self._threads.append(t_sys)
            t_sys.start()

    def pause(self):  self.paused = True
    def resume(self): self.paused = False

    def stop(self):
        self.recording = False
        for t in self._threads:
            t.join(timeout=5)
        # Restore taskbar right away — don't make the user wait through encoding
        if self._taskbar_hidden:
            show_taskbar()
            self._taskbar_hidden = False
        self._save()

    def _capture_video(self):
        interval = 1.0 / FPS
        while self.recording:
            if not self.paused:
                if self.region:
                    x, y, w, h = self.region
                    w -= w % 2  # H.264 requires even dimensions
                    h -= h % 2
                    # Take full screenshot then crop for accuracy
                    img = pyautogui.screenshot()
                    arr = np.array(img)
                    cropped = arr[y:y+h, x:x+w]
                    frame = cv2.cvtColor(cropped, cv2.COLOR_RGB2BGR)
                else:
                    img = pyautogui.screenshot()
                    frame = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
                # Final safety net: trim any stray odd row/col before storing
                fh, fw = frame.shape[:2]
                if fw % 2 or fh % 2:
                    frame = frame[:fh - (fh % 2), :fw - (fw % 2)]
                with self._lock:
                    self._video_frames.append(frame)
            time.sleep(interval)

    def _capture_audio(self):
        self._audio = pyaudio.PyAudio()
        try:
            self._stream = self._audio.open(
                format=AUDIO_FORMAT, channels=AUDIO_CHANNELS,
                rate=AUDIO_RATE, input=True, frames_per_buffer=AUDIO_CHUNK,
            )
            while self.recording:
                if not self.paused:
                    data = self._stream.read(AUDIO_CHUNK, exception_on_overflow=False)
                    with self._lock:
                        self._audio_frames.append(data)
                else:
                    time.sleep(0.05)
        except Exception as e:
            print(f"[Audio] {e}")
        finally:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
            if self._audio:
                self._audio.terminate()

    def _capture_system_audio(self):
        """Captures whatever is playing through the default speaker
        (music, video, calls, etc.) via WASAPI loopback / soundcard
        loopback monitor — separate from the microphone."""
        try:
            speaker = sc.default_speaker()
            loopback_mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            with loopback_mic.recorder(samplerate=AUDIO_RATE) as rec:
                while self.recording:
                    if not self.paused:
                        data = rec.record(numframes=AUDIO_CHUNK)  # float32, shape (n, channels)
                        if data.ndim > 1 and data.shape[1] > 1:
                            mono = data.mean(axis=1)
                        else:
                            mono = data.reshape(-1)
                        mono = np.clip(mono, -1.0, 1.0)
                        pcm16 = (mono * 32767).astype(np.int16)
                        with self._lock:
                            self._sys_audio_frames.append(pcm16.tobytes())
                    else:
                        time.sleep(0.05)
        except Exception as e:
            print(f"[SystemAudio] {e}")

    @staticmethod
    def _mix_pcm16(bytes_a, bytes_b):
        """Mixes two mono 16-bit PCM byte streams of possibly different
        lengths (shorter one is zero-padded) and clips to avoid overflow."""
        arr_a = np.frombuffer(bytes_a, dtype=np.int16).astype(np.int32) if bytes_a else np.zeros(0, dtype=np.int32)
        arr_b = np.frombuffer(bytes_b, dtype=np.int16).astype(np.int32) if bytes_b else np.zeros(0, dtype=np.int32)
        n = max(len(arr_a), len(arr_b))
        if len(arr_a) < n:
            arr_a = np.pad(arr_a, (0, n - len(arr_a)))
        if len(arr_b) < n:
            arr_b = np.pad(arr_b, (0, n - len(arr_b)))
        mixed = np.clip(arr_a + arr_b, -32768, 32767).astype(np.int16)
        return mixed.tobytes()

    def _save(self):
        if not self._video_frames:
            print("[Save] No frames captured.")
            return

        tmp_dir   = os.path.join(os.path.expanduser("~"), "Videos", "Screen Recordings")
        os.makedirs(tmp_dir, exist_ok=True)

        ts        = datetime.now().strftime("%Y%m%d_%H%M%S")
        video_tmp = os.path.join(tmp_dir, f"vtmp_{ts}.mp4")
        audio_tmp = os.path.join(tmp_dir, f"atmp_{ts}.wav")
        final_out = self.output_path

        mic_bytes = b"".join(self._audio_frames) if self._audio_frames else b""
        sys_bytes = b"".join(self._sys_audio_frames) if self._sys_audio_frames else b""
        has_audio = bool(mic_bytes) or bool(sys_bytes)

        if mic_bytes and sys_bytes:
            final_audio_bytes = self._mix_pcm16(mic_bytes, sys_bytes)
            print("[Save] Mixed microphone + system audio")
        else:
            final_audio_bytes = mic_bytes or sys_bytes

        print(f"[Save] Writing {len(self._video_frames)} frames...")
        writer = imageio.get_writer(
            video_tmp, fps=FPS, codec="libx264",
            quality=8, macro_block_size=1,
            ffmpeg_params=["-pix_fmt", "yuv420p"]
        )
        for frame in self._video_frames:
            writer.append_data(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        writer.close()
        print(f"[Save] Video written: {video_tmp}")

        if has_audio:
            wf = wave.open(audio_tmp, "wb")
            wf.setnchannels(AUDIO_CHANNELS)
            wf.setsampwidth(2)
            wf.setframerate(AUDIO_RATE)
            wf.writeframes(final_audio_bytes)
            wf.close()
            print(f"[Save] Audio written: {audio_tmp}")

            ffmpeg = get_ffmpeg_exe()
            cmd = [ffmpeg, "-y",
                   "-i", video_tmp,
                   "-i", audio_tmp,
                   "-c:v", "copy",
                   "-c:a", "aac",
                   "-shortest", final_out]
            result = subprocess.run(cmd, capture_output=True, text=True)
            print(f"[ffmpeg] code={result.returncode}")

            if os.path.exists(video_tmp): os.remove(video_tmp)
            if os.path.exists(audio_tmp): os.remove(audio_tmp)

            if not os.path.exists(final_out):
                print("[Save] Merge failed — saving video only.")
                self.output_path = final_out.replace(".mp4", "_videoonly.mp4")
                shutil.move(video_tmp, self.output_path)
            else:
                print(f"[Save] Saved: {final_out}")
        else:
            shutil.move(video_tmp, final_out)
            print(f"[Save] Saved (no audio): {final_out}")


# ── GUI ────────────────────────────────────────────────────────────────────────
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Screen Recorder")
        self.geometry("500x700")
        self.resizable(False, False)
        self.configure(bg=DARK_BG)

        self.recorder            = ScreenRecorder()
        self.record_audio        = tk.BooleanVar(value=True)
        self.record_system_audio = tk.BooleanVar(value=False)
        self.exclude_taskbar     = tk.BooleanVar(value=True)
        self.minimize_self       = tk.BooleanVar(value=True)
        self._hotkeys_active     = False
        self.floating            = None
        self.save_dir            = tk.StringVar(
            value=str(Path.home() / "Videos" / "Screen Recordings"))
        self.capture_mode    = tk.StringVar(value="full")
        self._region         = None
        self._timer_id       = None
        self._elapsed        = 0

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if not DEPS_OK:
            messagebox.showerror("Missing Dependencies",
                f"Could not import:\n{MISSING_DEP}\n\nRun: pip install -r requirements.txt")

    def _build_ui(self):
        # Header
        hdr = tk.Frame(self, bg=DARK_BG)
        hdr.pack(fill="x", padx=24, pady=(24, 0))
        tk.Label(hdr, text="⏺", font=("Helvetica", 22), fg=ACCENT, bg=DARK_BG).pack(side="left")
        tk.Label(hdr, text=" Screen Recorder", font=("Helvetica", 18, "bold"),
                 fg=TEXT, bg=DARK_BG).pack(side="left")

        # Timer panel
        tf = tk.Frame(self, bg=PANEL_BG, highlightbackground=BORDER, highlightthickness=1)
        tf.pack(fill="x", padx=24, pady=16)
        self.timer_lbl = tk.Label(tf, text="00:00:00", bg=PANEL_BG,
                                  fg=TEXT, font=("Courier", 42, "bold"))
        self.timer_lbl.pack(pady=(20, 4))
        self.status_lbl = tk.Label(tf, text="● Ready", bg=PANEL_BG,
                                   fg=TEXT_DIM, font=("Helvetica", 11))
        self.status_lbl.pack(pady=(0, 6))
        self.region_lbl = tk.Label(tf, text="", bg=PANEL_BG,
                                   fg=ACCENT, font=("Helvetica", 9))
        self.region_lbl.pack(pady=(0, 14))

        # Controls
        ctrl = tk.Frame(self, bg=DARK_BG)
        ctrl.pack(pady=4)
        self.btn_rec   = self._btn(ctrl, "⏺  Start Recording", ACCENT,   self._on_record)
        self.btn_pause = self._btn(ctrl, "⏸  Pause",           PANEL_BG, self._on_pause)
        self.btn_stop  = self._btn(ctrl, "⏹  Stop & Save",     DANGER,   self._on_stop)
        self.btn_rec.grid(row=0, column=0, padx=5)
        self.btn_pause.grid(row=0, column=1, padx=5)
        self.btn_stop.grid(row=0, column=2, padx=5)
        self.btn_pause.config(state="disabled")
        self.btn_stop.config(state="disabled")

        # Capture Mode
        mode_frame = tk.LabelFrame(self, text="  Capture Mode  ", bg=DARK_BG, fg=TEXT_DIM,
                                   font=("Helvetica", 10), bd=1, relief="groove")
        mode_frame.pack(fill="x", padx=24, pady=(16, 0))

        for label, val in [("🖥  Full Screen", "full"), ("✂  Select Region", "region")]:
            row = tk.Frame(mode_frame, bg=DARK_BG)
            row.pack(fill="x", padx=16, pady=4)
            tk.Radiobutton(row, text=label, variable=self.capture_mode, value=val,
                           bg=DARK_BG, fg=TEXT, selectcolor=PANEL_BG,
                           activebackground=DARK_BG, font=("Helvetica", 11),
                           command=self._on_mode_change).pack(side="left")

        self.region_row = tk.Frame(mode_frame, bg=DARK_BG)
        self.region_row.pack(fill="x", padx=32, pady=(0, 10))
        self._btn(self.region_row, "🖱  Draw Region", PANEL_BG,
                  self._pick_region, small=True).pack(side="left")
        self.picked_lbl = tk.Label(self.region_row, text="No region selected",
                                   bg=DARK_BG, fg=TEXT_DIM, font=("Helvetica", 9))
        self.picked_lbl.pack(side="left", padx=10)
        self.region_row.pack_forget()

        # Options
        opts = tk.LabelFrame(self, text="  Options  ", bg=DARK_BG, fg=TEXT_DIM,
                             font=("Helvetica", 10), bd=1, relief="groove")
        opts.pack(fill="x", padx=24, pady=12)

        taskbar_row = tk.Frame(opts, bg=DARK_BG)
        taskbar_row.pack(fill="x", padx=16, pady=(10, 4))
        tk.Label(taskbar_row, text="🚫  Hide Taskbar from Recording", bg=DARK_BG, fg=TEXT,
                 font=("Helvetica", 11)).pack(side="left")
        self.taskbar_chk = tk.Checkbutton(taskbar_row, variable=self.exclude_taskbar,
                                          bg=DARK_BG, fg=ACCENT, selectcolor=PANEL_BG,
                                          activebackground=DARK_BG)
        self.taskbar_chk.pack(side="right")

        minimize_row = tk.Frame(opts, bg=DARK_BG)
        minimize_row.pack(fill="x", padx=16, pady=(4, 4))
        tk.Label(minimize_row, text="🪟  Hide This App While Recording", bg=DARK_BG, fg=TEXT,
                 font=("Helvetica", 11)).pack(side="left")
        self.minimize_chk = tk.Checkbutton(minimize_row, variable=self.minimize_self,
                                           bg=DARK_BG, fg=ACCENT, selectcolor=PANEL_BG,
                                           activebackground=DARK_BG)
        self.minimize_chk.pack(side="right")

        audio_row = tk.Frame(opts, bg=DARK_BG)
        audio_row.pack(fill="x", padx=16, pady=(4, 4))
        tk.Label(audio_row, text="🎙  Record Microphone", bg=DARK_BG, fg=TEXT,
                 font=("Helvetica", 11)).pack(side="left")
        self.audio_chk = tk.Checkbutton(audio_row, variable=self.record_audio,
                                        bg=DARK_BG, fg=ACCENT, selectcolor=PANEL_BG,
                                        activebackground=DARK_BG)
        self.audio_chk.pack(side="right")

        sysaudio_row = tk.Frame(opts, bg=DARK_BG)
        sysaudio_row.pack(fill="x", padx=16, pady=(4, 4))
        tk.Label(sysaudio_row, text="🔊  Record System Audio (what you hear)", bg=DARK_BG,
                 fg=TEXT if SOUNDCARD_OK else TEXT_DIM,
                 font=("Helvetica", 11)).pack(side="left")
        self.sysaudio_chk = tk.Checkbutton(sysaudio_row, variable=self.record_system_audio,
                                           bg=DARK_BG, fg=ACCENT, selectcolor=PANEL_BG,
                                           activebackground=DARK_BG,
                                           state="normal" if SOUNDCARD_OK else "disabled")
        self.sysaudio_chk.pack(side="right")
        if not SOUNDCARD_OK:
            tk.Label(opts, text="    (install: pip install soundcard)", bg=DARK_BG,
                     fg=TEXT_DIM, font=("Helvetica", 8)).pack(fill="x", padx=16, pady=(0, 2))

        dir_row = tk.Frame(opts, bg=DARK_BG)
        dir_row.pack(fill="x", padx=16, pady=(4, 10))
        tk.Label(dir_row, text="📁  Save to", bg=DARK_BG, fg=TEXT,
                 font=("Helvetica", 11)).pack(side="left")
        self._btn(dir_row, "Browse", PANEL_BG, self._browse, small=True).pack(side="right")
        tk.Label(dir_row, textvariable=self.save_dir, bg=DARK_BG, fg=TEXT_DIM,
                 font=("Helvetica", 9), wraplength=200, justify="right").pack(side="right", padx=8)

        self.footer_lbl = tk.Label(self, text="Output: MP4  ·  20 FPS  ·  Full screen",
                                   bg=DARK_BG, fg=TEXT_DIM, font=("Helvetica", 9))
        self.footer_lbl.pack(pady=(4, 16))

    def _btn(self, parent, text, color, cmd, small=False):
        return tk.Button(parent, text=text, bg=color, fg=TEXT,
                         font=("Helvetica", 9 if small else 11, "bold"),
                         relief="flat", cursor="hand2",
                         padx=10 if small else 14, pady=4 if small else 8,
                         command=cmd, activebackground=ACCENT, activeforeground=TEXT)

    def _on_mode_change(self):
        if self.capture_mode.get() == "region":
            self.region_row.pack(fill="x", padx=32, pady=(0, 10))
            # Taskbar option still applies in region mode — it's now a
            # real OS-level hide, not just a crop, so it works here too.
        else:
            self.region_row.pack_forget()
            self._region = None
            self.picked_lbl.config(text="No region selected")
            self.footer_lbl.config(text="Output: MP4  ·  20 FPS  ·  Full screen")

    def _pick_region(self):
        self.withdraw()
        self.after(200, self._open_selector)

    def _open_selector(self):
        RegionSelector(self, self._on_region_picked)

    def _on_region_picked(self, region):
        self.deiconify()
        if region:
            self._region = region
            x, y, w, h = region
            self.picked_lbl.config(text=f"  {w}×{h}  at ({x},{y})", fg=SUCCESS)
            self.footer_lbl.config(text=f"Output: MP4  ·  20 FPS  ·  Region {w}×{h}")
            self.region_lbl.config(text=f"Region: {w}×{h} px")
        else:
            self.picked_lbl.config(text="Cancelled — no region set", fg=DANGER)

    def _on_record(self):
        if not DEPS_OK:
            return
        if self.capture_mode.get() == "region" and not self._region:
            messagebox.showwarning("No Region", "Please draw a region first.")
            return

        # Show hide/hotkey instructions BEFORE starting capture, so this
        # dialog itself never ends up in the recording.
        if self.minimize_self.get():
            tip = ("This window will hide shortly after recording starts, "
                   "so it doesn't appear in your video.\n\n"
                   "A small floating control bar will appear in the corner "
                   "of your screen — use it to pause or stop the recording.")
            if HOTKEY_OK:
                tip += (f"\n\nYou can also use the keyboard:\n"
                        f"  {STOP_HOTKEY.upper()}  →  stop and save\n"
                        f"  {PAUSE_HOTKEY.upper()}  →  pause / resume")
            messagebox.showinfo("Recording is about to start", tip)

        save_path = self.save_dir.get()
        Path(save_path).mkdir(parents=True, exist_ok=True)
        ts  = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = os.path.join(save_path, f"recording_{ts}.mp4")

        hide_tb  = self.exclude_taskbar.get()
        sys_aud  = self.record_system_audio.get() and SOUNDCARD_OK

        # Decide region
        if self.capture_mode.get() == "region":
            region = self._region
            if hide_tb:
                self.region_lbl.config(text=f"Region {region[2]}×{region[3]} — taskbar hidden ✓")
            else:
                self.region_lbl.config(text=f"Region {region[2]}×{region[3]}")
        elif hide_tb:
            region = get_work_area()
            x, y, w, h = region
            self.region_lbl.config(text=f"Capturing {w}×{h} — taskbar hidden ✓")
        else:
            region = None
            self.region_lbl.config(text="Capturing full screen")

        self.recorder.start(out, record_audio=self.record_audio.get(),
                             record_system_audio=sys_aud,
                             region=region, hide_taskbar_os=hide_tb)
        self._elapsed = 0
        self._tick()
        self.btn_rec.config(state="disabled")
        self.btn_pause.config(state="normal")
        self.btn_stop.config(state="normal")
        self.audio_chk.config(state="disabled")
        self.sysaudio_chk.config(state="disabled")
        self.taskbar_chk.config(state="disabled")
        self.minimize_chk.config(state="disabled")
        self._set_status("● Recording", DANGER)

        # Hide the app window itself so it doesn't appear in the recording,
        # and replace it with a small floating control bar instead.
        if self.minimize_self.get():
            self._register_hotkeys()
            self.after(150, self._hide_self)

    def _hide_self(self):
        self.iconify()
        self.floating = FloatingControl(self, on_pause=self._on_pause, on_stop=self._on_stop)

    def _restore_self(self):
        if self.floating is not None:
            try:
                self.floating.destroy()
            except Exception:
                pass
            self.floating = None
        self.deiconify()
        self.lift()

    def _register_hotkeys(self):
        if not HOTKEY_OK:
            return
        try:
            keyboard.add_hotkey(STOP_HOTKEY, lambda: self.after(0, self._on_stop))
            keyboard.add_hotkey(PAUSE_HOTKEY, lambda: self.after(0, self._on_pause))
            self._hotkeys_active = True
        except Exception as e:
            print(f"[Hotkeys] Could not register: {e}")
            self._hotkeys_active = False

    def _unregister_hotkeys(self):
        if not HOTKEY_OK or not self._hotkeys_active:
            return
        try:
            keyboard.remove_hotkey(STOP_HOTKEY)
            keyboard.remove_hotkey(PAUSE_HOTKEY)
        except Exception as e:
            print(f"[Hotkeys] Could not unregister: {e}")
        self._hotkeys_active = False

    def _on_pause(self):
        if self.recorder.paused:
            self.recorder.resume()
            self.btn_pause.config(text="⏸  Pause")
            self._set_status("● Recording", DANGER)
            self._tick()
        else:
            self.recorder.pause()
            self.btn_pause.config(text="▶  Resume")
            self._set_status("⏸  Paused", YELLOW)
            if self._timer_id:
                self.after_cancel(self._timer_id)
        if self.floating is not None:
            self.floating.set_paused(self.recorder.paused)

    def _on_stop(self):
        self._unregister_hotkeys()
        self._restore_self()
        self._set_status("⏳ Saving…", TEXT_DIM)
        if self._timer_id:
            self.after_cancel(self._timer_id)
        self.btn_rec.config(state="disabled")
        self.btn_pause.config(state="disabled")
        self.btn_stop.config(state="disabled")
        threading.Thread(target=self._do_stop, daemon=True).start()

    def _do_stop(self):
        self.recorder.stop()
        self.after(0, self._on_saved)

    def _on_saved(self):
        self._set_status("✔  Saved!", SUCCESS)
        self.region_lbl.config(text="")
        self.btn_rec.config(state="normal")
        self.btn_pause.config(state="disabled", text="⏸  Pause")
        self.btn_stop.config(state="disabled")
        self.audio_chk.config(state="normal")
        self.sysaudio_chk.config(state="normal" if SOUNDCARD_OK else "disabled")
        self.taskbar_chk.config(state="normal")
        self.minimize_chk.config(state="normal")
        messagebox.showinfo("Saved", f"Recording saved to:\n{self.recorder.output_path}")

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.save_dir.get())
        if d:
            self.save_dir.set(d)

    def _tick(self):
        self._elapsed += 1
        h = self._elapsed // 3600
        m = (self._elapsed % 3600) // 60
        s = self._elapsed % 60
        text = f"{h:02d}:{m:02d}:{s:02d}"
        self.timer_lbl.config(text=text)
        if self.floating is not None:
            self.floating.set_time(text)
        self._timer_id = self.after(1000, self._tick)

    def _set_status(self, text, color):
        self.status_lbl.config(text=text, fg=color)

    def _on_close(self):
        # If the window is closed mid-recording, make sure the taskbar
        # comes back and the floating control / hotkeys are cleaned up
        # instead of leaving anything stuck.
        if self.recorder.recording:
            self.recorder.recording = False
        self._unregister_hotkeys()
        if self.floating is not None:
            try:
                self.floating.destroy()
            except Exception:
                pass
        show_taskbar()
        self.destroy()


# ── Entry ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    app = App()
    app.mainloop()