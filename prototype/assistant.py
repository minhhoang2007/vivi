#!/data/data/com.termux/files/usr/bin/python
"""Basic on-device voice assistant for Galaxy A15 (Termux + Termux:API + llama-server).

v2: common commands go through a fast rule-based path (no model call, instant),
the model only handles what the rules don't catch. Spoken replies for actions are
written by code, so the small model can't say something wrong.

Usage:
  python assistant.py           type to it
  python assistant.py --voice   press Enter, speak, it answers out loud
  python assistant.py --once    listen once, act, speak, exit (home-screen shortcut)
"""
import datetime
import html
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8080"
SERVER = BASE + "/v1/chat/completions"
HISTORY_TURNS = 2
state = {"last_device": None}

# ---------------------------------------------------------------- tools
# Each tool returns the sentence to speak.

def sh(*cmd, timeout=15):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return (r.stdout + r.stderr).strip()


def set_timer(seconds=60, **_):
    seconds = int(seconds)
    sh("am", "start", "-a", "android.intent.action.SET_TIMER",
       "--ei", "android.intent.extra.alarm.LENGTH", str(seconds),
       "--ez", "android.intent.extra.alarm.SKIP_UI", "true")
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    parts = [f"{v} {u}{'s' if v != 1 else ''}" for v, u in ((h, "hour"), (m, "minute"), (s, "second")) if v]
    return "Timer set for " + " ".join(parts) + "."


def set_alarm(hour=7, minute=0, **_):
    hour, minute = int(hour), int(minute)
    sh("am", "start", "-a", "android.intent.action.SET_ALARM",
       "--ei", "android.intent.extra.alarm.HOUR", str(hour),
       "--ei", "android.intent.extra.alarm.MINUTES", str(minute),
       "--ez", "android.intent.extra.alarm.SKIP_UI", "true")
    return f"Alarm set for {datetime.time(hour, minute).strftime('%I:%M %p').lstrip('0')}."


def flashlight(on=True, **_):
    state["last_device"] = "flashlight"
    sh("termux-torch", "on" if on else "off")
    return f"Flashlight {'on' if on else 'off'}."


def wifi(on=True, **_):
    state["last_device"] = "wifi"
    sh("termux-wifi-enable", "true" if on else "false")
    return f"Wi-Fi {'on' if on else 'off'}."


def volume(level=7, **_):
    level = max(0, min(15, int(level)))
    sh("termux-volume", "music", str(level))
    return f"Volume {level}."


# Common apps on a Galaxy, used when the package list can't be read.
KNOWN_APPS = {
    "youtube": "com.google.android.youtube", "chrome": "com.android.chrome",
    "gmail": "com.google.android.gm", "maps": "com.google.android.apps.maps",
    "play store": "com.android.vending", "camera": "com.sec.android.app.camera",
    "gallery": "com.sec.android.gallery3d", "settings": "com.android.settings",
    "clock": "com.sec.android.app.clockpackage", "calculator": "com.sec.android.app.popupcalculator",
    "calendar": "com.samsung.android.calendar", "notes": "com.samsung.android.app.notes",
    "messages": "com.samsung.android.messaging", "phone": "com.samsung.android.dialer",
    "contacts": "com.samsung.android.app.contacts", "my files": "com.sec.android.app.myfiles",
    "spotify": "com.spotify.music", "telegram": "org.telegram.messenger",
    "zalo": "com.zing.zalo", "messenger": "com.facebook.orca", "facebook": "com.facebook.katana",
    "instagram": "com.instagram.android", "tiktok": "com.ss.android.ugc.trill",
    "whatsapp": "com.whatsapp", "discord": "com.discord", "termux": "com.termux",
}


def open_app(name="", **_):
    name = name.lower().strip()
    pkg = KNOWN_APPS.get(name)
    if not pkg:
        key = name.replace(" ", "")
        pkgs = [p.replace("package:", "") for p in sh("pm", "list", "packages").splitlines()
                if p.startswith("package:")]
        hits = [p for p in pkgs if key and key in p.lower().replace(".", "")]
        if not hits:
            return f"I couldn't find an app called {name}."
        pkg = min(hits, key=len)
    out = sh("am", "start", "-a", "android.intent.action.MAIN",
             "-c", "android.intent.category.LAUNCHER", "-p", pkg)
    if "Error" in out or "does not exist" in out:
        return f"I couldn't open {name}."
    return f"Opening {name}."


def battery(**_):
    b = json.loads(sh("termux-battery-status") or "{}")
    charging = b.get("status") == "CHARGING"
    return f"Battery is at {b.get('percentage')} percent{', charging' if charging else ''}."


def now(**_):
    return "It's " + datetime.datetime.now().strftime("%I:%M %p").lstrip("0") + "."


def today(**_):
    return "Today is " + datetime.datetime.now().strftime("%A, %B %d") + "."


def notifications(**_):
    try:
        items = json.loads(sh("termux-notification-list") or "[]")
    except json.JSONDecodeError:
        return "I can't read notifications yet. Give Termux API notification access."
    items = [n for n in items if n.get("title")][:3]
    if not items:
        return "No new notifications."
    return " ".join(f"{n['packageName'].split('.')[-1]}: {n['title']}." for n in items)


def share_message(app="", text="", **_):
    """Open the chat app's share screen with the text filled in. You pick who and press send."""
    app = normalize(app or "")
    if app not in CHAT_APPS:
        app = normalize(ask("Which app? Zalo, Messenger or Telegram?"))
        if app not in CHAT_APPS:
            return "Sorry, I didn't catch the app."
    if not text.strip():
        text = ask("What should I say?")
        if not text:
            return "Okay, never mind."
    out = sh("am", "start", "-a", "android.intent.action.SEND", "-t", "text/plain",
             "--es", "android.intent.extra.TEXT", text, "-p", KNOWN_APPS[app])
    if "Error" in out:
        return f"{app.title()} doesn't seem to be installed."
    return f"Opening {app.title()}. Pick who to send it to."


def web_search(query="", **_):
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        page = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
    except Exception:
        return "I'm offline, so I can't search right now."
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S)[:3]
    found = "\n".join(html.unescape(re.sub(r"<.*?>", "", s)).strip() for s in snippets)
    if not found:
        return "I didn't find anything."
    return chat([{"role": "user", "content":
                  f"Search results:\n{found}\n\nUsing only these, answer in one or two short "
                  f"spoken sentences: {query}"}], max_tokens=70)


TOOLS = {
    "set_timer": set_timer, "set_alarm": set_alarm, "flashlight": flashlight,
    "wifi": wifi, "volume": volume, "open_app": open_app, "battery": battery,
    "time": now, "date": today, "notifications": notifications,
    "share_message": share_message, "web_search": web_search,
}

# ---------------------------------------------------------------- fast path (no model)

WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20,
           "thirty": 30, "forty": 40, "forty five": 45, "fifty": 50, "half an": 0.5}
UNIT = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hour": 3600}
NUM = r"(\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, WORDNUM), key=len, reverse=True)) + r")"


def _num(s):
    return float(s) if s[0].isdigit() else WORDNUM[s]


def _onoff(t):
    if re.search(r"\b(off|disable|stop|kill)\b", t):
        return False
    if re.search(r"\b(on|enable|start)\b", t):
        return True
    return None


CHAT_APPS = ["messenger", "zalo", "telegram", "whatsapp", "instagram", "discord"]
# Words speech recognition tends to hear instead of the app name.
ALIASES = {
    r"\b(jello|jalo|zallo|zalo|salo|sallo|z a l o|zero|angelo|gelo|dalo)\b": "zalo",
    r"\b(messager|message app|facebook messenger)\b": "messenger",
    r"\b(tele gram|telegraph)\b": "telegram",
    r"\b(whats app|what's app)\b": "whatsapp",
    r"\b(you tube)\b": "youtube",
}


def normalize(t):
    t = t.lower().strip(" ?.!,")
    for pat, rep in ALIASES.items():
        t = re.sub(pat, rep, t)
    return t


def fast_route(t):
    t = normalize(t)

    if re.search(r"\b(flash ?light|torch|light)\b", t) and _onoff(t) is not None:
        return "flashlight", {"on": _onoff(t)}
    if re.search(r"\b(wi-?fi|internet)\b", t) and _onoff(t) is not None:
        return "wifi", {"on": _onoff(t)}
    if re.search(r"\b(it|that)\b", t) and _onoff(t) is not None and state["last_device"]:
        return state["last_device"], {"on": _onoff(t)}

    if "timer" in t:
        total = sum(_num(n) * UNIT[u] for n, u in
                    re.findall(NUM + r"\s*(s|sec|second|m|min|minute|h|hour)s?\b", t))
        if total:
            return "set_timer", {"seconds": int(total)}

    m = re.search(r"(alarm|wake me)\D*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", t)
    if m:
        h, mi, ap = int(m.group(2)), int(m.group(3) or 0), (m.group(4) or "").replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        return "set_alarm", {"hour": h, "minute": mi}

    if "battery" in t:
        return "battery", {}
    if re.search(r"\b(what time|the time|time is it)\b", t):
        return "time", {}
    if re.search(r"\b(what day|the date|today's date)\b", t):
        return "date", {}
    m = re.search(r"volume\D*(\d{1,2})", t)
    if m:
        return "volume", {"level": int(m.group(1))}
    if re.search(r"\bmute\b", t):
        return "volume", {"level": 0}
    apps = "|".join(CHAT_APPS)
    m = re.match(rf"(?:send|message|text|tell)\s+(.+?)(?:\s+to\s+[\w ]+?)?\s+(?:on|via|in|with)\s+({apps})$", t)
    if m:
        body = "" if re.fullmatch(r"(a |an )?(message|text|msg)", m.group(1)) else m.group(1)
        return "share_message", {"app": m.group(2), "text": body}
    m = re.match(rf"({apps})[, ]+(?:tell\s+[\w ]+?\s+(?:that\s+)?|send\s+)?(.+)", t)
    if m and not re.match(r"(open|launch|start)\b", t):
        return "share_message", {"app": m.group(1), "text": m.group(2)}
    m = re.search(rf"\b(?:send|message|text)\b.*\b(?:on|via|in)\s+({apps})\b", t)
    if m:
        return "share_message", {"app": m.group(1), "text": ""}
    m = re.match(r"(open|launch|start)\s+(.+)", t)
    if m:
        return "open_app", {"name": m.group(2)}
    if "notification" in t:
        return "notifications", {}
    m = re.match(r"(search|google|look up)\s+(for\s+)?(.+)", t)
    if m:
        return "web_search", {"query": m.group(3)}
    return None

# ---------------------------------------------------------------- model path

SYSTEM = """You are a friendly voice assistant on the user's phone.
Choose a tool if the request needs one. Otherwise tool is "none" and reply is a short friendly answer.
Tools: share_message(app, text), web_search(query), set_timer(seconds), set_alarm(hour, minute), open_app(name), none
Apps for share_message: messenger, zalo, telegram, whatsapp, instagram, discord.
Examples:
"send I'm on my way on messenger" -> {"tool":"share_message","args":{"app":"messenger","text":"I'm on my way"},"reply":""}
"zalo mom that I'll be late" -> {"tool":"share_message","args":{"app":"zalo","text":"I'll be late"},"reply":""}
"who won the game last night" -> {"tool":"web_search","args":{"query":"who won the game last night"},"reply":""}
"I'm bored" -> {"tool":"none","args":{},"reply":"Want a fun fact or a quick riddle?"}
"thanks" -> {"tool":"none","args":{},"reply":"Anytime!"}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": ["share_message", "web_search", "set_timer",
                                            "set_alarm", "open_app", "none"]},
        "args": {"type": "object"},
        "reply": {"type": "string"},
    },
    "required": ["tool", "args", "reply"],
}


def chat(messages, schema=None, max_tokens=80):
    body = {
        "messages": messages,
        "temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5,
        "max_tokens": max_tokens, "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"schema": schema}}
    req = urllib.request.Request(SERVER, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    out = json.loads(urllib.request.urlopen(req, timeout=120).read())
    return out["choices"][0]["message"]["content"].strip()


# ---- prompt cache: the system prompt is read once, saved, and restored before each question.
# Qwen3.5 mixes attention with recurrent layers, which can't rewind to a shared prefix on their
# own, so we save the state right after the system prompt and load it back each time.
CACHE = {"sys": None, "user_tpl": None}
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


def init_cache():
    try:
        mark = "@@QUESTION@@"
        full = post("/apply-template", {
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": mark}],
            "add_generation_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False}})["prompt"]
        before, after = full.split(mark)
        cut = before.rindex("<|im_start|>user")
        CACHE["sys"], CACHE["user_tpl"] = before[:cut], before[cut:] + "{q}" + after
        post("/completion", {"prompt": CACHE["sys"], "n_predict": 0, "cache_prompt": True})
        post("/slots/0?action=save", {"filename": "router.bin"})
        print("(system prompt cached)")
    except Exception as e:
        CACHE["sys"] = None
        print(f"(prompt cache off: {e})")


def route_with_model(text):
    if CACHE["sys"]:
        try:
            post("/slots/0?action=restore", {"filename": "router.bin"})
            prompt = CACHE["sys"] + CACHE["user_tpl"].replace("{q}", text)
            out = post("/completion", dict(SAMPLING, prompt=prompt, n_predict=80,
                                           json_schema=SCHEMA, cache_prompt=True))
            return json.loads(out["content"])
        except Exception:
            pass
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]
    return json.loads(chat(msgs, SCHEMA))


history = []


def handle(text):
    t0 = time.time()
    route = fast_route(text)
    path = "fast"
    if route is None:
        path = "model"
        try:
            plan = route_with_model(text)
        except Exception as e:
            return f"Sorry, something went wrong: {e}"
        name, args = plan.get("tool", "none"), plan.get("args") or {}
        route = (name, args) if name in TOOLS else None
        reply = plan.get("reply") or "Okay."
    if route:
        name, args = route
        try:
            reply = TOOLS[name](**(args if isinstance(args, dict) else {}))
        except TypeError:
            reply = "I didn't get all the details for that."
        except Exception as e:
            reply = f"That didn't work: {e}"
    history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": reply}])
    del history[:-2 * HISTORY_TURNS]
    print(f"  ({time.time() - t0:.1f}s, {path}, {route[0] if route else 'chat'})")
    return reply

# ---------------------------------------------------------------- voice

def listen():
    print("Listening...")
    return sh("termux-speech-to-text", timeout=30)


def ask(question):
    print("Assistant:", question)
    if MODE in ("--voice", "--once"):
        subprocess.run(["termux-tts-speak", "-l", "en", "-r", "1.1", question])
        ans = listen()
        print("You:", ans)
        return ans.strip()
    return input("You: ").strip()


def speak(text):
    subprocess.Popen(["termux-tts-speak", "-l", "en", "-r", "1.1", text])


MODE = sys.argv[1] if len(sys.argv) > 1 else "--text"


def main():
    mode = MODE
    init_cache()
    if mode == "--once":
        text = listen()
        if text:
            print("You:", text)
            reply = handle(text)
            print("Assistant:", reply)
            speak(reply)
        return
    while True:
        try:
            if mode == "--voice":
                input("\n[Enter to talk, Ctrl+C to quit] ")
                text = listen()
                print("You:", text)
            else:
                text = input("\nYou: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            break
        if not text:
            continue
        reply = handle(text)
        print("Assistant:", reply)
        if mode == "--voice":
            speak(reply)


if __name__ == "__main__":
    main()
