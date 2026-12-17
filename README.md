# Jarvis for Mac

A "Hey Jarvis" voice assistant for macOS that runs entirely on your Mac. It's an add-on for [OpenJarvis](https://github.com/open-jarvis/OpenJarvis), and it uses Ollama for answers.

- **Call it:** say "Hey Jarvis" or press **Control + Option + J**.
- **Talk:** it stays on screen until you say "stop", "go away" or "goodbye Jarvis", or press the shortcut again.
- **Mac control:** it can open apps, folders and websites, search Google or YouTube, set the volume, control music, switch dark mode and report the battery. Before it quits an app or puts the Mac to sleep, it asks you to say "yes". It won't run shell commands, delete anything, send messages, buy things or shut down.
- **On screen:** an animated orb in the top-right corner, captions and a glow around the screen edge.
- **Privacy:** audio stays on the Mac, and the background log doesn't record what you say.

## How it works

| File | What it does |
|---|---|
| `jarvis_wake.py` | Main listener. openWakeWord (`hey_jarvis_v0.1`) is checked by faster-whisper `base.en`, replies come from Ollama `qwen3:8b`, and Kokoro speaks them in the `bm_george` voice. Reloads itself when its files change. |
| `mac_actions.py` | The fixed list of Mac commands Jarvis may carry out. |
| `overlay.swift` | The orb, captions and edge glow, plus the Control+Option+J shortcut. |
| `launcher.c` | A small app wrapper, so macOS grants microphone access to "Jarvis Listener". |
| `bin/` | `jarvis-wake` (run it), `jarvis-auto on/off/status` (start at login), `jarvis-call` (call it from a terminal). |
| `launchd/` | The login item and the app's `Info.plist`. |

## Setup (macOS, Apple silicon)

1. Install [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) in `~/.openjarvis`, and install [Ollama](https://ollama.com).
2. Download the model: `ollama pull qwen3:8b`
3. Add the Python packages: `~/.openjarvis/.venv/bin/python -m pip install -r requirements.txt`. Kokoro also needs `brew install espeak-ng` and spaCy's `en_core_web_sm` model.
4. Copy `jarvis_wake.py`, `mac_actions.py`, `overlay.swift` and `launcher.c` into `~/.openjarvis/wake/`. Copy the files in `bin/` to `~/.local/bin/`.
5. Build the orb: `swiftc -O overlay.swift -o jarvis-overlay` (in `~/.openjarvis/wake/`)
6. Try it: `jarvis-wake --list-mics`, then `jarvis-wake --mic "MacBook Air Microphone"`

To start Jarvis at login, build `launcher.c` into `~/Applications/Jarvis Listener.app/Contents/MacOS/JarvisListener`. Add `launchd/Info.plist` to the app and sign it with `codesign -s -`. Put `launchd/local.jarvis.listener.plist` in `~/Library/LaunchAgents/`, replacing `YOUR_USER` with your username, then run `jarvis-auto on`.

## Licences

The `hey_jarvis` wake-word model from openWakeWord is licensed for **non-commercial use only**. Check the licences of OpenJarvis, Kokoro, faster-whisper and Qwen before you reuse this.
