"""A fixed list of things "Hey Jarvis" may do on this Mac.

Speech is matched against the patterns below. Nothing said is ever run as a
shell command or script, and the language model cannot trigger an action.
"""
import difflib, re, subprocess, urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


@dataclass
class Action:
    name: str                          # what was understood (used in tests)
    run: Callable[[], str]             # does it, returns the spoken reply
    confirm: Optional[str] = None      # question to ask first


ALIASES = {"chrome": "google chrome", "vs code": "visual studio code", "vscode": "visual studio code",
           "code": "visual studio code", "settings": "system settings", "system preferences": "system settings",
           "word": "microsoft word", "excel": "microsoft excel", "powerpoint": "microsoft powerpoint",
           "teams": "microsoft teams", "zoom": "zoom.us", "apple music": "music", "app store": "app store"}
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
         "instagram": "https://www.instagram.com", "github": "https://github.com", "chatgpt": "https://chatgpt.com",
         "claude": "https://claude.ai", "whatsapp": "https://web.whatsapp.com", "netflix": "https://www.netflix.com",
         "amazon": "https://www.amazon.in", "linkedin": "https://www.linkedin.com", "facebook": "https://www.facebook.com",
         "twitter": "https://x.com", "x": "https://x.com", "reddit": "https://www.reddit.com",
         "wikipedia": "https://www.wikipedia.org", "google maps": "https://maps.google.com",
         "google drive": "https://drive.google.com", "google calendar": "https://calendar.google.com",
         "spotify": "https://open.spotify.com"}
FOLDERS = {n: Path.home() / n.title() for n in ("downloads", "documents", "desktop", "pictures", "movies")}
NUMBERS = {w: i * 10 for i, w in enumerate("zero ten twenty thirty forty fifty sixty seventy eighty ninety hundred".split())}


def sh(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def osa(script):
    r = sh("osascript", "-e", script)
    if r.returncode:
        raise PermissionError(r.stderr.strip())
    return r.stdout.strip()


def apps():
    found = {}
    for root in ("/System/Applications", "/System/Applications/Utilities", "/Applications",
                 "/Applications/Utilities", str(Path.home() / "Applications")):
        for p in [*Path(root).glob("*.app"), *Path(root).glob("*/*.app")]:
            if p.stem != "Jarvis Listener" and "uninstall" not in p.stem.lower():
                found[p.stem.lower()] = p
    found["safari"] = Path("/Applications/Safari.app")
    found["finder"] = Path("/System/Library/CoreServices/Finder.app")
    return found


def find_app(name):
    name = re.sub(r"^(the|my)\s+|\s+(app|application|browser)$", "", name.strip().lower())
    known = apps()
    name = ALIASES.get(name, name)
    if name in known:
        return known[name]
    squash = {k.replace(" ", ""): k for k in known}
    if name.replace(" ", "") in squash:
        return known[squash[name.replace(" ", "")]]
    close = difflib.get_close_matches(name, known, 1, 0.84) if len(name) > 4 else []
    return known[close[0]] if close else None


def open_one(name):
    key = re.sub(r"^(the|my)\s+|\s+(website|site|folder|app)$", "", name.strip().lower())
    if key in FOLDERS:
        return key, lambda: sh("open", str(FOLDERS[key]))
    app = find_app(name)
    if app:
        return app.stem, lambda: sh("open", "-a", str(app))
    if key in SITES:
        return key, lambda: sh("open", SITES[key])
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|org|net|in|io|ai|dev|edu)", key):
        return key, lambda: sh("open", "https://" + key)
    return None


def set_volume(change=None, to=None):
    now = osa("output volume of (get volume settings)")
    if not now.isdigit():
        return "This sound output doesn't let me change its volume."
    new = max(0, min(100, to if to is not None else int(now) + change))
    osa(f"set volume output volume {new} without output muted")
    return f"Volume is at {new} percent."


def player():
    """Return the music app to control: whichever is running, Spotify first."""
    for name in ("Spotify", "Music"):
        if sh("pgrep", "-x", name).returncode == 0:
            return name


def media(command, done):
    def run():
        name = player()
        if not name:
            return "Spotify and Music are both closed. Ask me to open one first."
        osa(f'tell application "{name}" to {command}')
        return done
    return run


def battery():
    out = sh("pmset", "-g", "batt").stdout
    m = re.search(r"(\d+)%", out)
    if not m:
        return "I couldn't read the battery level."
    return f"The battery is at {m[1]} percent" + (" and plugged in." if "AC Power" in out else ".")


def web_search(site, query):
    base = "https://www.youtube.com/results?search_query=" if site == "youtube" else "https://www.google.com/search?q="
    def run():
        sh("open", base + urllib.parse.quote_plus(query))
        return f"Here are the results for {query}."
    return Action(f"search {site}: {query}", run)


def quit_app(app):
    def run():
        osa(f'tell application "{app}" to quit')     # normal quit, so apps can still ask to save
        return f"I've asked {app.stem} to quit."
    return run


def dark(value, text):
    def run():
        osa(f'tell application "System Events" to tell appearance preferences to set dark mode to {value}')
        return text
    return run


def understand(text) -> Optional[Action]:
    t = re.sub(r"[,!?;:\"]|\.(?=\s|$)", "", text.lower()).replace("%", " percent").strip()
    t = re.sub(r"\s+", " ", t)
    while True:
        s = re.sub(r"^(hey jarvis|jarvis|please|ok|okay|now|can you|could you|would you|will you|i want you to|"
                   r"i want to|go ahead and|just) ", "", t)
        if s == t:
            break
        t = s
    t = re.sub(r"( please| for me| now| on my mac| jarvis)+$", "", t)

    if re.match(r"(shut ?down|restart|reboot|log ?out|delete|erase|remove|uninstall|empty|send|buy|pay|install)\b", t):
        return Action("refuse", lambda: "I'm not able to do that by voice. Please do it yourself.")

    m = re.match(r"(?:search|look up|google)(?: (google|youtube|the web|the internet|online))?(?: for)? (.+?)(?: on (google|youtube))?$", t)
    if m:
        return web_search("youtube" if "youtube" in (m[1], m[3]) else "google", m[2])
    m = re.match(r"play (.+) on youtube$", t)
    if m:
        return web_search("youtube", m[1])

    m = re.match(r"(?:open(?: up)?|launch|start|go to|show me|bring up|switch to) (.+)$", t)
    if m:
        whole = open_one(m[1])
        names = [m[1]] if whole else re.split(r" and (?:open )?", m[1])
        hits = [open_one(n) for n in names]
        if all(hits):
            def run():
                bad = [n for n, go in hits if go().returncode]
                return f"I couldn't open {' or '.join(bad)}." if bad else f"Opening {' and '.join(n for n, _ in hits)}."
            return Action("open " + ", ".join(n for n, _ in hits), run)
        if t.split()[0] in ("open", "launch"):
            missing = names[[bool(h) for h in hits].index(False)]
            return Action("open ?", lambda: f"I couldn't find an app called {missing}.")

    m = re.match(r"(?:quit|close|exit) (.+)$", t)
    if m:
        app = find_app(m[1])
        if not app or app.stem == "Finder":
            return Action("quit ?", lambda: f"I can't close {m[1]}.")
        return Action(f"quit {app.stem}", quit_app(app), f"Do you want me to quit {app.stem}?")

    m = re.search(r"\bvolume (?:to |at )?(\d{1,3}|" + "|".join(NUMBERS) + r")\b", t)
    if m and re.match(r"(set|turn|change|put|make|volume|raise|lower|increase|decrease)\b", t):
        if re.search(r"\bby\b", t) is None:
            n = int(m[1]) if m[1].isdigit() else NUMBERS[m[1]]
            return Action(f"volume {n}", lambda: set_volume(to=n))
    if re.match(r"((turn|raise|increase|put) )?(up )?(the |my )?(volume|sound)( up)?$|(turn it up|louder)$", t) and t not in ("volume", "sound"):
        return Action("volume up", lambda: set_volume(12))
    if re.match(r"(turn|lower|decrease|reduce) (down )?(the |my )?(volume|sound)( down)?$|(volume down|turn it down|quieter)$", t):
        return Action("volume down", lambda: set_volume(-12))
    if re.match(r"unmute\b", t):
        return Action("unmute", lambda: (osa("set volume without output muted"), "Sound is back on.")[1])
    if re.match(r"mute\b", t):
        return Action("mute", lambda: (osa("set volume with output muted"), "Muted.")[1])

    if re.match(r"(pause|stop)( the| my)?( music| song| playback| spotify)?$", t):
        return Action("pause", media("pause", "Paused."))
    if re.match(r"(play|resume)( the| my| some)?( music| song| playback| spotify)?$", t):
        return Action("play", media("play", "Playing."))
    if re.match(r"(next|skip)( the| this)?( song| track)?$|play the next (song|track)$", t):
        return Action("next", media("next track", "Next song."))
    if re.match(r"(previous|last|go back a)( song| track)$|play the previous (song|track)$", t):
        return Action("previous", media("previous track", "Going back."))

    if re.match(r"(turn on |switch to |enable |use )?dark mode( on)?$", t):
        return Action("dark on", dark("true", "Dark mode is on."))
    if re.match(r"(turn off |disable )dark mode$|(turn on |switch to |enable |use )?light mode$", t):
        return Action("dark off", dark("false", "Light mode is on."))
    if re.search(r"\bbattery\b", t) and re.match(r"(how|what|check|battery|is)", t):
        return Action("battery", battery)
    if re.match(r"(turn off|switch off|sleep) (the |my )?(display|screen)$|lock (the |my )?(screen|mac|computer)$", t):
        return Action("display off", lambda: (sh("pmset", "displaysleepnow"), "Turning off the screen.")[1])
    if re.match(r"(go to sleep|sleep( now)?|put (the |my )?(mac|computer|laptop) to sleep|sleep (the |my )?(mac|computer|laptop))$", t):
        return Action("sleep", lambda: (sh("pmset", "sleepnow"), "")[1], "Do you want me to put the Mac to sleep?")
    return None


def perform(action):
    try:
        return action.run()
    except PermissionError as e:
        if "-1743" in str(e) or "not allowed" in str(e).lower() or "not authori" in str(e).lower():
            return "macOS blocked that. Please allow Jarvis Listener under Automation in Privacy and Security settings."
        return "That didn't work."
    except Exception:
        return "That didn't work."


def is_yes(text):
    t = re.sub(r"[^\w\s]", "", text.lower()).strip()
    return bool(re.match(r"(yes|yeah|yep|yup|sure|do it|go ahead|confirm|please do)\b", t)) and not re.search(r"\b(no|not|dont|stop|cancel)\b", t)
