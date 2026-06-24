# 🎥 Screen Recorder

A lightweight Python screen recorder with full-screen capture, microphone audio, and a clean dark-themed GUI.

---

## Features

- ⏺ **Full-screen recording** at 20 FPS
- 🎙 **Microphone audio** capture (optional toggle)
- ⏸ **Pause / Resume** mid-recording
- 💾 **Save as MP4** (H.264 + AAC)
- 🗂 **Custom output directory**
- ⏱ Live recording timer

---

## Requirements

- Python 3.8+
- `ffmpeg` bundled via `imageio-ffmpeg` (no manual install needed)
- For microphone on Linux: `portaudio` system package

---

## Setup

### 1. Install Python dependencies

```bash
pip install -r requirements.txt
```

### Linux users — install PortAudio first:
```bash
sudo apt install portaudio19-dev python3-tk
```

### macOS users:
```bash
brew install portaudio
```

### Windows:
No extra system packages needed. If `pyaudio` fails to install:
```bash
pip install pipwin
pipwin install pyaudio
```

---

## Run

```bash
python recorder.py
```

---

## How it works

| Step | Detail |
|------|--------|
| Screen capture | `pyautogui.screenshot()` grabs full screen at 20 FPS |
| Audio capture | `pyaudio` reads from default microphone |
| Video encoding | `imageio` + bundled `ffmpeg` encodes H.264 MP4 |
| Merge | `ffmpeg` combines video + audio into final `.mp4` |

---

## Output

Files are saved as:
```
~/Videos/recording_YYYYMMDD_HHMMSS.mp4
```
You can change the save directory in the app.

---

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Black screen | Run with screen access permissions (macOS: System Preferences → Privacy → Screen Recording) |
| No audio | Check microphone permissions; ensure default input device is set |
| `pyaudio` install error | See platform notes above |
| Choppy video | Close heavy background apps; lower screen resolution |
