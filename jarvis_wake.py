"""Hands-free "Hey Jarvis" for OpenJarvis. Everything runs on this Mac.

Wake word -> glowing overlay -> record -> transcribe -> act or reply -> keep
listening briefly for a follow-up. Mac control is limited to the fixed list in
mac_actions.py; the language model itself has no tools. Audio stays in memory.
"""
import argparse, datetime, io, json, logging, os, queue, re, subprocess, sys, threading, time
import urllib.request, warnings, wave
from collections import deque
from pathlib import Path

warnings.filterwarnings("ignore")
logging.getLogger().setLevel(logging.ERROR)
import numpy as np
import sounddevice as sd
import soundfile as sf

HERE = Path(__file__).resolve().parent
RATE, BLOCK = 16000, 1280            # 80 ms blocks, as openWakeWord expects
SEC = BLOCK / RATE
OLLAMA = "http://127.0.0.1:11434"
CHAT_MODEL = "qwen3:8b"              # used if installed, else the OpenJarvis default
HEAR_MODEL = "base.en"
KEEP_LOADED = "2h"                  # how long the language model stays in memory after use
CALLED = threading.Event()           # set by the keyboard shortcut, or by jarvis-call
BACKGROUND_THRESHOLD = 0.25          # wake sensitivity at login; raise it if Jarvis wakes by mistake
HEAR_HINT = "Jarvis, open Chrome. Set the volume to 40%. Search YouTube for music."
NAME_HINT = "Hey Jarvis. Hey Travis. Hey Harvey."     # makes the name check choose between sound-alikes
NAME = re.compile(r"\bj[aeiou]+r+v[aeiou]+s?e?s?\b", re.I)
SOUND_ALIKE = re.compile(r"\b(travis|harvey|harvest|charlie|service|marvin|javier|garvey)\b", re.I)
WATCHED = ("jarvis_wake.py", "mac_actions.py", "jarvis-overlay")   # Jarvis reloads when these change
LEAVE = re.compile(r"((ok(ay)?|alright|all right|please|thanks?|thank you|no|now|and|you can|you may|you could|can you|"
                   r"could you) )*(stop|stop listening|stop it|cancel|never ?mind|that'?s all|that is all|that will be all|"
                   r"that'?ll be all|(good)?bye( bye)?|good night|leave|leave now|leave me( alone)?|go|go away|"
                   r"go now|move|disable|disable yourself|deactivate|dismiss(ed)?|exit|close|hide|disappear|"
                   r"turn off|switch off|turn yourself off|you'?re dismissed|be quiet|shut up)"
                   r"( (now|please|jarvis|thanks?|thank you|for now))*")
# Recognisers often turn plain noise into these, so alone they are not enough to send Jarvis away.
TOO_SHORT = {"bye", "bye bye", "go", "move", "close", "hide", "exit", "okay bye", "ok bye"}
THANKS = re.compile(r"(ok(ay)? )?(thanks?|thank you)( very much| so much| a lot)?( jarvis)?")
PERSONA = ("You are Jarvis, a warm, quick-witted voice assistant with the manner of a trusted butler. "
           "Talk like a person, not an article. Answer in one or two short spoken sentences and lead with "
           "the answer; only go longer if asked for detail. No markdown, lists or emoji. Use the conversation "
           "so far to understand follow-ups. If you don't know, or it needs live information such as news or "
           "weather, say so briefly. Never claim to have done something on the computer; if asked to, say you "
           "didn't catch the command. Mention the date or time only if asked: it is {now}.")


def say(msg):
    print(msg, flush=True)


def rms(block):
    return float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))


def to_wav(blocks):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(np.concatenate(blocks).tobytes())
    return buf.getvalue()


def refresh_devices():
    """PortAudio caches devices, so reload them when no stream is open (earbuds come and go)."""
    sd.stop()
    sd._terminate()
    sd._initialize()


def chime():
    t = np.linspace(0, 0.1, 2400, endpoint=False)
    tone = np.concatenate([np.sin(2 * np.pi * f * t) * np.hanning(t.size) for f in (660, 990)])
    try:
        sd.play((0.13 * tone).astype("float32"), 24000)
    except sd.PortAudioError:
        pass                         # the chime is optional


def muted():
    try:
        out = subprocess.run(["osascript", "-e", "get volume settings"], capture_output=True, text=True, timeout=3).stdout
        return "output muted:true" in out or "output volume:0," in out
    except (OSError, subprocess.SubprocessError):
        return False


class Overlay:
    """The on-screen glow. Everything still works if it cannot start."""
    def __init__(self, enabled):
        self.proc = None
        if enabled and (HERE / "jarvis-overlay").exists():
            try:
                self.proc = subprocess.Popen([str(HERE / "jarvis-overlay")], stdin=subprocess.PIPE, text=True,
                                             stdout=subprocess.PIPE, bufsize=1, stderr=subprocess.DEVNULL)
                threading.Thread(target=self.watch_shortcut, args=(self.proc.stdout,), daemon=True).start()
            except OSError:
                pass

    @staticmethod
    def watch_shortcut(pipe):
        for line in pipe:
            if line.strip() == "hotkey":
                CALLED.set()
            elif line.strip() == "hotkey-unavailable":
                say("! Another app already uses Control+Option+J, so the shortcut is off.")

    def send(self, kind, value):
        if self.proc:
            try:
                self.proc.stdin.write(f"{kind} {' '.join(str(value).split())}\n")
            except (OSError, ValueError):
                self.proc = None

    def state(self, s, text=None):
        if text is not None:
            self.send("text", text)
        self.send("state", s)

    def level(self, v):
        self.send("level", f"{v:.2f}")


class Voice:
    """How loud the room is, and how loud the person who said "Hey Jarvis" is."""
    def __init__(self, levels, by_shortcut=False):
        r = list(levels) or [100.0]
        self.room = float(np.median(r[:-12] or r))
        self.person = max(float(np.percentile(r[-10:], 80)), self.room * 1.2)
        if by_shortcut:              # no wake word to measure, so assume clearly above the room
            self.room = float(np.median(r)); self.person = max(self.room * 3, 600.0)
        self.limit = max(250.0, (self.room * self.person) ** 0.5)


class Dismissed(Exception):
    """The shortcut was pressed while Jarvis was already here."""


def record(read, voice, start_within=None, on_level=None, idle=None):
    """Record one request, ending after a second of quiet.

    With start_within it gives up (None) if nobody speaks in time; without it,
    it waits for as long as it takes. idle() runs on every block while waiting."""
    blocks, quiet, voiced, waited, started = [], 0.0, 0, 0, False
    while (block := read()) is not None:
        blocks.append(block)
        waited += 1
        loud = rms(block)
        if on_level:
            on_level(min(1.0, max(0.0, (loud - voice.room) / max(voice.person * 1.2 - voice.room, 200))))
        if waited <= 4:              # skip our own chime or voice tail
            continue
        if loud > voice.limit:
            voiced += 1; quiet = 0.0
        else:
            quiet += SEC
        if not started:
            if voiced >= 4:
                started = True
            else:
                if quiet >= 0.5:
                    voiced = 0       # a bump or cough, not speech
                blocks = blocks[-14:]
                if start_within and waited * SEC > start_within:
                    return None
                if idle:
                    idle(waited * SEC)
        elif quiet >= 1.0 or len(blocks) * SEC > 15:
            break
    return to_wav(blocks) if started else None


def post(path, body, timeout=180):
    req = urllib.request.Request(OLLAMA + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def warm(model):
    """Load the language model in the background while the person is still talking."""
    def go():
        try:
            post("/api/generate", {"model": model, "keep_alive": KEEP_LOADED, "options": {"num_ctx": 4096}}).read()
        except OSError:
            pass
    threading.Thread(target=go, daemon=True).start()


def sentences(model, history, question):
    """Yield the reply one sentence at a time, so speech can start early."""
    now = datetime.datetime.now().strftime("%A %d %B %Y, %I:%M %p")
    body = {"model": model, "stream": True, "think": False, "keep_alive": KEEP_LOADED,
            "options": {"num_predict": 300, "temperature": 0.6, "num_ctx": 4096},
            "messages": [{"role": "system", "content": PERSONA.format(now=now)}, *history,
                         {"role": "user", "content": question}]}
    clean = lambda s: re.sub(r"[*_#`]+|[\U0001F000-\U0001FAFF☀-➿]", "", s).strip()
    buf = ""
    with post("/api/chat", body) as r:
        for line in r:
            buf += json.loads(line).get("message", {}).get("content", "")
            while (m := re.match(r"(.{12,}?[.!?][\"')]?)\s+(?=\S)", buf, re.S)):
                buf = buf[m.end():]
                if clean(m[1]):
                    yield clean(m[1])
    if clean(buf):
        yield clean(buf)


class Updater:
    """Restart into the new version when Jarvis's own files change, but only while idle."""
    def __init__(self):
        self.loaded = self.seen = self.stamp()
        self.checked = time.time()

    @staticmethod
    def stamp():
        return tuple((HERE / f).stat().st_mtime if (HERE / f).exists() else 0 for f in WATCHED)

    def ready(self):
        if time.time() - self.checked < 2:
            return False
        self.checked, before, self.seen = time.time(), self.seen, self.stamp()
        if self.seen == self.loaded or self.seen != before:   # unchanged, or still being written
            return False
        for f in WATCHED[:2]:
            try:
                compile((HERE / f).read_text(), f, "exec")
            except (SyntaxError, OSError, ValueError) as e:
                say(f"! Update ignored, {f} has a problem: {e}")
                self.loaded = self.seen
                return False
        return True


class UpdateFound(Exception):
    pass


class Jarvis:
    def __init__(self, a):
        say("Loading Jarvis...")
        from faster_whisper import WhisperModel
        from openwakeword.model import Model
        import mac_actions
        from openjarvis.core.config import load_config
        from openjarvis.speech.kokoro_tts import KokoroTTSBackend
        self.a, self.actions = a, mac_actions
        cfg = load_config()
        self.llm = a.model or self.pick_model(cfg.intelligence.default_model)
        self.wake = Model(wakeword_models=["hey_jarvis_v0.1"], inference_framework="onnx")
        self.ears = WhisperModel(HEAR_MODEL, device="cpu", compute_type="int8")
        self.tts, self.voice_id = KokoroTTSBackend(device="cpu"), cfg.speech.voice_id
        self.mic = int(a.mic) if a.mic and a.mic.isdigit() else a.mic
        self.tts.synthesize("Ready.", voice_id=self.voice_id)      # load the voice now, silently
        self.updater = Updater()
        self.ui = Overlay(not a.test_wav and not a.no_visuals)
        self.history, self.last_turn, self.asked = [], 0.0, None
        self.silent = False

    @staticmethod
    def pick_model(default):
        try:
            names = [m["name"] for m in json.load(urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5))["models"]]
            return CHAT_MODEL if CHAT_MODEL in names else default
        except (OSError, KeyError, ValueError):
            return CHAT_MODEL

    def log(self, private, public):
        say(public if self.a.background else private)

    # ---- listening -------------------------------------------------------
    def open_mic(self):
        return sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, device=self.mic)

    def is_name(self, blocks, score=0.0):
        """Second opinion on the wake word: was it really "Jarvis"?

        A strong match is only overruled when a sound-alike name is clearly heard."""
        audio = np.concatenate(blocks).astype(np.float32)
        audio *= 0.5 / max(float(np.abs(audio).max()), 1.0)
        segs = self.ears.transcribe(audio, language="en", initial_prompt=NAME_HINT, without_timestamps=True, beam_size=1,
                                    condition_on_previous_text=False)[0]
        heard = " ".join(s.text for s in segs)
        return bool(NAME.search(heard)) or (score >= 0.7 and not SOUND_ALIKE.search(heard))

    def wait_for_wake(self, source):
        """Returns (Voice, read), where read() continues with audio heard during the name check."""
        self.wake.reset()
        levels, heard, n = deque(maxlen=75), False, 0
        recent, backlog = deque(maxlen=27), deque()
        read = lambda: backlog.popleft() if backlog else source()
        while (block := read()) is not None:
            if not self.a.test_wav and self.updater.ready():
                raise UpdateFound
            recent.append(block)
            if CALLED.is_set() and n >= 3:
                CALLED.clear()
                say("\nCalled with the shortcut. Listening...")
                return Voice(levels, by_shortcut=True), read
            score = self.wake.predict(block)["hey_jarvis_v0.1"]
            n += 1
            heard = heard or bool(block.any())
            levels.append(rms(block))
            if n == 60 and not heard:
                say("! The microphone is sending only silence. Allow microphone access in System Settings > "
                    "Privacy & Security > Microphone, or choose another with --mic.")
            if score >= self.a.threshold:
                # Check twice: the detector can fire before the name is finished. Audio heard
                # meanwhile goes to the backlog, so the start of the question is never lost.
                for attempt in range(2):
                    for _ in range(3 if attempt == 0 else 2):
                        if (extra := source()) is not None:
                            recent.append(extra); backlog.append(extra); levels.append(rms(extra))
                            score = max(score, self.wake.predict(extra)["hey_jarvis_v0.1"])
                    result = []
                    check = threading.Thread(target=lambda c=list(recent), v=score: result.append(self.is_name(c, v)),
                                             daemon=True)
                    check.start()
                    while check.is_alive() and not self.a.test_wav:
                        extra = source()
                        recent.append(extra); backlog.append(extra)
                        score = max(score, self.wake.predict(extra)["hey_jarvis_v0.1"])
                    check.join()
                    if result and result[0]:
                        say(f"\nWake word heard ({score:.2f}). Listening...")
                        return Voice(levels), read
                say(f"Ignored something that only sounded like my name ({score:.2f}).")
                self.wake.reset(); recent.clear(); backlog.clear()
        return None, read

    def while_waiting(self, seconds):
        if CALLED.is_set():
            CALLED.clear()
            raise Dismissed
        if seconds > 10 and self.updater.ready():
            raise UpdateFound

    def hear(self, voice, **kw):
        """Listen once, without the wake word."""
        try:
            refresh_devices()
            with self.open_mic() as s:
                return record(lambda: s.read(BLOCK)[0][:, 0].copy(), voice, on_level=self.ui.level, **kw)
        except (sd.PortAudioError, ValueError):
            time.sleep(1)            # the microphone is changing over; the caller tries again
            return None

    @staticmethod
    def loudness(wav):
        """How loud the main voice in a recording is."""
        x = np.frombuffer(wav[44:], dtype=np.int16)
        levels = sorted(rms(x[i:i + BLOCK]) for i in range(0, max(1, len(x) - BLOCK), BLOCK))
        return float(np.mean(levels[-5:]))   # the loudest parts, so short phrases count too

    def transcribe(self, wav):
        segs = [s for s in self.ears.transcribe(io.BytesIO(wav), language="en", initial_prompt=HEAR_HINT,
                                                condition_on_previous_text=False)[0]
                if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0]
        text = " ".join(s.text.strip() for s in segs)
        text = re.sub(r"^\W*((hey|hay|hi)\W+)?jarvis\b\W*", "", text, flags=re.I).strip()
        kept = []                    # noise can make the recogniser repeat itself
        for part in re.split(r"(?<=[.!?])\s+", text):
            if part.lower() not in (k.lower() for k in kept):
                kept.append(part)
        text = " ".join(kept)
        return text if re.search(r"\w", text) else ""

    def find_action(self, text):
        """Match the whole request, else one clear command among overheard sentences."""
        action = self.actions.understand(text)
        parts = re.split(r"(?<=[.!?])\s+", text)
        if len(parts) > 1 and (action is None or action.name.endswith("?")):
            for part in parts:
                found = self.actions.understand(part)
                if found and found.name != "refuse" and not found.name.endswith("?"):
                    return found
        return action

    # ---- speaking --------------------------------------------------------
    def play(self, audio):
        """Play speech with the glow following it. True if "Hey Jarvis" interrupted it."""
        if self.a.test_wav:
            return False
        data, sr = sf.read(io.BytesIO(audio), dtype="float32")
        step = int(sr * 0.05)
        env = [float(np.sqrt(np.mean(data[i:i + step] ** 2))) for i in range(0, len(data), step)]
        top = max(max(env), 1e-4)
        for _ in range(4):
            mic = None
            try:
                refresh_devices()
                try:
                    mic = self.open_mic(); mic.start()
                except (sd.PortAudioError, ValueError):
                    mic = None       # still speak, just without interruption
                self.wake.reset()
                recent = deque(maxlen=27)
                sd.play(data, sr)
                if self.asked:
                    say(f"        (first sound {time.time() - self.asked:.1f}s after the request)")
                    self.asked = None
                start, length = time.time(), len(data) / sr
                while (at := time.time() - start) < length + 0.1:
                    if CALLED.is_set():
                        CALLED.clear()
                        say("Interrupted.")
                        return True
                    self.ui.level(env[min(int(at / 0.05), len(env) - 1)] / top * 0.9)
                    if mic:
                        recent.append(mic.read(BLOCK)[0][:, 0].copy())
                        if self.wake.predict(recent[-1])["hey_jarvis_v0.1"] >= 0.5 and self.is_name(list(recent), 0.5):
                            say("Interrupted.")
                            return True
                    else:
                        time.sleep(0.06)
                return False
            except sd.PortAudioError:
                time.sleep(1)
            finally:
                sd.stop()
                if mic:
                    mic.close()
        say("! No working speaker found. Check the sound output in System Settings.")
        return False

    def speak(self, text):
        self.log(f"Jarvis: {text}", "Replying.")
        audio = self.tts.synthesize(text, voice_id=self.voice_id).audio
        self.ui.state("speaking", text + ("   (Your Mac is muted)" if self.silent else ""))
        return self.play(audio)

    def chat(self, question):
        """Think and speak at the same time. True if interrupted."""
        if time.time() - self.last_turn > 300:
            self.history.clear()     # a fresh conversation after five minutes
        out, stop, started = queue.Queue(), threading.Event(), time.time()

        def think():
            try:
                for s in sentences(self.llm, self.history[-10:], question):
                    if stop.is_set():
                        break
                    out.put((s, self.tts.synthesize(s, voice_id=self.voice_id).audio))
            except Exception as e:
                out.put((None, e))
            out.put(None)
        threading.Thread(target=think, daemon=True).start()

        said, interrupted = [], False
        while (item := out.get()) is not None:
            text, audio = item
            if text is None:
                say(f"! Could not get a reply ({audio}). Is Ollama running?")
                if not said:
                    self.speak("Sorry, I can't reach my language model right now.")
                break
            if not said:
                say(f"        (started replying after {time.time() - started:.1f}s)")
            said.append(text)
            self.log(f"Jarvis: {text}", "Replying.")
            self.ui.state("speaking", text + ("   (Your Mac is muted)" if self.silent else ""))
            if self.play(audio):
                stop.set(); interrupted = True
                break
        if said:
            self.history += [{"role": "user", "content": question}, {"role": "assistant", "content": " ".join(said)}]
        self.last_turn = time.time()
        return interrupted

    # ---- conversation ----------------------------------------------------
    def act(self, action, voice):
        if self.a.test_wav:
            say(f"[would do] {action.name}" + (" after a yes" if action.confirm else "")); return False
        if action.confirm:
            self.speak(action.confirm)
            self.ui.state("listening")
            wav = self.hear(voice, start_within=8)
            if not (wav and self.actions.is_yes(self.transcribe(wav))):
                return self.speak("Okay, I'll leave it.")
            self.ui.state("thinking", "")
        reply = self.actions.perform(action)
        return self.speak(reply) if reply else False

    def respond(self, wav, voice, first):
        """Returns "leave", "stay", "ignored" or "interrupted"."""
        self.asked = time.time()
        text = self.transcribe(wav)
        plain = re.sub(r"[^\w\s']", "", text.lower()).strip()
        parts = [re.sub(r"[^\w\s']", "", p.lower()).strip() for p in re.split(r"(?<=[.!?])\s+", text)]
        said = next((p for p in [plain, *parts] if p and LEAVE.fullmatch(p) and p not in TOO_SHORT), None)
        if said:                     # a fixed command, so safe to show even in the quiet background log
            self.log(f"You:    {text}", f'Told to leave ("{said}").')
            return "leave"
        loud = self.loudness(wav)
        if not text or plain in TOO_SHORT or (not first and loud < max(voice.room * 1.25, voice.person * 0.5)):
            self.log(f"(ignored: {text!r})", "Ignored background sound.")
            return "ignored"
        voice.person = 0.7 * voice.person + 0.3 * max(loud, voice.room * 1.2)   # follow the speaker's level
        self.ui.state("thinking", text)
        self.log(f"You:    {text}", "Request heard.")
        if THANKS.fullmatch(plain):
            return "interrupted" if self.speak("Anytime.") else "stay"
        action = self.find_action(text)
        return "interrupted" if (self.act(action, voice) if action else self.chat(text)) else "stay"

    def converse(self, wav, voice):
        """Stay on screen and keep talking until told to leave."""
        first = True
        while True:
            if wav:
                self.silent = muted()    # say so on screen, or a muted Mac looks like no reply
                result = self.respond(wav, voice, first)
                if result == "leave":
                    return
                if result != "ignored":
                    first = False
                    self.ui.state("listening", "")
            self.asked = None
            wav = self.hear(voice, idle=self.while_waiting)

    def run(self):
        warm(self.llm)
        say(f'Microphone: {sd.query_devices(self.mic, "input")["name"]}\nModel: {self.llm}\n'
            'Ready. Say "Hey Jarvis" or press Control+Option+J, then ask. Press Ctrl+C to stop.')
        while True:
            try:
                refresh_devices()
                with self.open_mic() as s:
                    voice, read = self.wait_for_wake(lambda: s.read(BLOCK)[0][:, 0].copy())
                    self.ui.state("listening", "")
                    chime()
                    warm(self.llm)
                    wav = record(read, voice, on_level=self.ui.level, idle=self.while_waiting)
                self.converse(wav, voice)
                self.ui.state("hidden")
                say("Left. Waiting to be called.")
            except Dismissed:
                self.ui.state("hidden")
                say("Dismissed with the shortcut. Waiting to be called.")
            except UpdateFound:
                say("Update found. Reloading...")
                if self.ui.proc:
                    self.ui.proc.stdin.close(); self.ui.proc.wait(timeout=5)
                os.execv(sys.executable, [sys.executable, str(HERE / "jarvis_wake.py"), *sys.argv[1:]])
            except (sd.PortAudioError, ValueError) as e:
                self.ui.state("hidden")
                say(f"! Microphone unavailable ({e}). Trying again in 3 seconds...")
                time.sleep(3)

    def test(self, path):
        pcm, sr = sf.read(path, dtype="int16")
        assert sr == RATE and pcm.ndim == 1
        chunks = iter([pcm[i:i + BLOCK] for i in range(0, len(pcm) - BLOCK + 1, BLOCK)])
        voice, read = self.wait_for_wake(lambda: next(chunks, None))
        if not voice:
            say("No wake word detected."); return
        wav = record(read, voice)
        if wav:
            self.respond(wav, voice, True)
        else:
            say("No question heard.")


def main():
    p = argparse.ArgumentParser(prog="jarvis-wake", description='Say "Hey Jarvis", then your question.')
    p.add_argument("--model", help=f"Ollama model (default: {CHAT_MODEL} if installed)")
    p.add_argument("--mic", help="microphone name or number (default: the Mac's input device)")
    p.add_argument("--threshold", type=float, default=0.5, help="higher = fewer false triggers (0-1)")
    p.add_argument("--no-visuals", action="store_true", help="turn off the on-screen glow")
    p.add_argument("--background", action="store_true", help="do not print what is said (used at login)")
    p.add_argument("--list-mics", action="store_true")
    p.add_argument("--test-wav", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.background:
        a.threshold = BACKGROUND_THRESHOLD
    if a.list_mics:
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"]:
                say(f"{i}: {d['name']}")
        return
    if not a.test_wav:
        import fcntl
        lock = open(HERE / "listener.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit('Jarvis is already listening. Just say "Hey Jarvis", or turn it off with: jarvis-auto off')
        import signal
        signal.signal(signal.SIGUSR1, lambda *_: CALLED.set())
    jarvis = Jarvis(a)
    jarvis.test(a.test_wav) if a.test_wav else jarvis.run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped listening.")
    except sd.PortAudioError as e:
        sys.exit(f"Audio device problem: {e}\nTry: jarvis-wake --list-mics")
