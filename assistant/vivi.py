#!/data/data/com.termux/files/usr/bin/python
"""Vivi: an offline Vietnamese voice assistant for Android (runs inside Termux).

Hearing: Zipformer-vi via sherpa-onnx (PhoWhisper as fallback)
Understanding: Vietnamese rule router, Qwen3.5-0.8B (llama.cpp) for anything else
Speaking: VieNeu-TTS daemon, Android TTS as fallback

  python vivi.py              type commands
  python vivi.py --voice      press Enter to talk, stops by itself when you finish
  python vivi.py --once       listen once, act, answer, exit (for a home-screen shortcut)
  python vivi.py --serve      background server for the Vivi Android app
  python vivi.py --unpair     forget the paired app (after reinstalling it)
  python vivi.py --stt-test   compare speech recognisers on one recording
  python vivi.py --collect    record yourself reading prompt sentences, for fine-tuning
"""
import datetime
import html
import json
import random
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
BASE = "http://127.0.0.1:8080"
WHISPER = f"{HOME}/whisper.cpp/build/bin/whisper-cli"
STT_MODEL = os.environ.get("STT_MODEL", f"{HOME}/models/phowhisper-base-q8.bin")
TTS_ENGINE = os.environ.get("TTS_ENGINE", "com.google.android.tts")
SHERPA = f"{HOME}/sherpa-onnx/build/bin/sherpa-onnx-offline"
# A Zipformer fine-tuned on your own voice (see stt/zipformer_finetune_colab.ipynb) is used first if present.
ZIP = next((d for d in (os.environ.get("STT_DIR", f"{HOME}/models/zipformer-vi-finetuned"),
                        f"{HOME}/models/sherpa-onnx-zipformer-vi-int8-2025-04-20") if os.path.isdir(d)),
           f"{HOME}/models/sherpa-onnx-zipformer-vi-int8-2025-04-20")
REC = f"{HOME}/.cache/rec.m4a"
WAV = f"{HOME}/.cache/rec.wav"
# Prompt text that nudges PhoWhisper towards app names and common command words.
STT_HINT = "Nhắn mẹ trên Zalo là tối con về muộn. Mở YouTube. Bật đèn pin. Hẹn giờ năm phút. Báo thức sáu giờ sáng."
MODE = sys.argv[1] if len(sys.argv) > 1 else "--text"


def cpu_layout():
    """Find the fast cores, so pinning works on any big.LITTLE phone and not only the Galaxy A15.
    Little cores are recognised by their "CPU part" id in /proc/cpuinfo (same rule as llm/cpu_profile.sh).
    Returns (list of fast core ids, total core count)."""
    little = {"0xd03", "0xd04", "0xd05", "0xd46", "0xd80"}   # Cortex-A53, A35, A55, A510, A520
    n = os.cpu_count() or 1
    big, cpu = [], None
    try:
        for line in open("/proc/cpuinfo"):
            key, _, val = line.partition(":")
            if key.strip() == "processor":
                cpu = int(val)
            elif key.strip() == "CPU part" and cpu is not None and val.strip() not in little:
                big.append(cpu)
    except (OSError, ValueError):
        pass
    if not big or len(big) > 4:   # only little cores, or no part ids: use up to four of the last cores
        big = list(range(max(0, n - 4), n))
    return big, n


BIG_CORES, N_CORES = cpu_layout()
state = {"last_device": None}


def sh(*cmd, timeout=20):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return (r.stdout + r.stderr).strip()


def plain(s):
    """Strip diacritics while keeping the length, so positions still line up with the original text."""
    out = []
    for ch in s.lower():
        if ch == "đ":
            out.append("d")
        else:
            out.append(unicodedata.normalize("NFD", ch)[0])
    return "".join(out)

# ---------------------------------------------------------------- Vietnamese numbers

DIGIT = {"khong": 0, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "tu": 4, "nam": 5, "lam": 5,
         "sau": 6, "bay": 7, "tam": 8, "chin": 9}
NUMWORDS = (r"(?:\d+|(?:(?:khong|mot|hai|ba|bon|tu|nam|lam|sau|bay|tam|chin|muoi|linh|le|tram|nghin|ngan|trieu)"
            r"(?:\s+|$|(?=\W)))+)")


def vnum(s):
    """Spoken Vietnamese number (diacritics stripped) -> int: 'muoi lam' 15, 'hai muoi tu' 24, 'mot nghin hai tram' 1200."""
    s = s.strip()
    if re.fullmatch(r"\d+", s):
        return int(s)
    w = s.split()
    total = cur = 0
    pending, prev, seen = None, None, False
    for i, x in enumerate(w):
        last = i == len(w) - 1
        if x in DIGIT and not (x == "tu" and prev != "muoi"):
            d, seen = DIGIT[x], True
            if prev in ("muoi", "linh", "le"):
                cur += d
            elif prev == "tram" and last:
                cur += d * 10            # "một trăm hai" = 120
            elif prev in ("nghin", "ngan") and last:
                cur += d * 100           # "hai nghìn ba" = 2300
            else:
                pending = d
        elif x == "muoi":
            cur += (pending if pending is not None else 1) * 10
            pending, seen = None, True
        elif x == "tram":
            cur += (pending if pending is not None else 1) * 100
            pending, seen = None, True
        elif x in ("nghin", "ngan", "trieu"):
            mul = 1000 if x != "trieu" else 1000000
            total += (cur + (pending or 0) or 1) * mul
            cur, pending, seen = 0, None, True
        elif x in ("linh", "le"):
            pass
        else:
            continue
        prev = x
    if not seen:
        return None
    return total + cur + (pending or 0)

# ---------------------------------------------------------------- tools (each returns the sentence to speak)

APPS = {
    "youtube": "com.google.android.youtube", "zalo": "com.zing.zalo",
    "messenger": "com.facebook.orca", "facebook": "com.facebook.katana",
    "tiktok": "com.ss.android.ugc.trill", "instagram": "com.instagram.android",
    "telegram": "org.telegram.messenger", "whatsapp": "com.whatsapp",
    "discord": "com.discord", "spotify": "com.spotify.music", "chrome": "com.android.chrome",
    "gmail": "com.google.android.gm", "ban do": "com.google.android.apps.maps",
    "maps": "com.google.android.apps.maps", "camera": "com.sec.android.app.camera",
    "may anh": "com.sec.android.app.camera", "thu vien anh": "com.sec.android.gallery3d",
    "bo suu tap": "com.sec.android.gallery3d", "cai dat": "com.android.settings",
    "dong ho": "com.sec.android.app.clockpackage", "may tinh": "com.sec.android.app.popupcalculator",
    "lich": "com.samsung.android.calendar", "ghi chu": "com.samsung.android.app.notes",
    "danh ba": "com.samsung.android.app.contacts", "tin nhan": "com.samsung.android.messaging",
    "dien thoai": "com.samsung.android.dialer", "cua hang": "com.android.vending",
    "termux": "com.termux",
}
CHAT_APPS = ["zalo", "messenger", "telegram", "whatsapp", "instagram", "discord", "facebook"]
WEEKDAY = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


UNSURE = "Mình nghe chưa rõ, bạn nói lại nhé?"

APP_LABELS = {
    "youtube": "YouTube", "zalo": "Zalo", "messenger": "Messenger", "facebook": "Facebook",
    "tiktok": "TikTok", "instagram": "Instagram", "telegram": "Telegram", "whatsapp": "WhatsApp",
    "discord": "Discord", "spotify": "Spotify", "chrome": "Chrome", "gmail": "Gmail",
    "ban do": "Bản đồ", "maps": "Maps", "camera": "Camera", "may anh": "Máy ảnh",
    "thu vien anh": "Thư viện ảnh", "bo suu tap": "Bộ sưu tập", "cai dat": "Cài đặt",
    "dong ho": "Đồng hồ", "may tinh": "Máy tính", "lich": "Lịch", "ghi chu": "Ghi chú",
    "danh ba": "Danh bạ", "tin nhan": "Tin nhắn", "dien thoai": "Điện thoại",
    "cua hang": "Cửa hàng", "termux": "Termux",
}


class NeedInput(Exception):
    pass


def start_intent(action, package=None, category=None, mime=None, extras=None, data=None, force_play=False):
    extras = extras or {}
    if MODE == "--serve":
        state.setdefault("intents", []).append({"action": action, "package": package, "category": category,
                                                "type": mime, "extras": extras, "data": data,
                                                "force_play": bool(force_play)})
        return ""
    cmd = ["am", "start", "-a", action]
    if data:
        cmd += ["-d", data]
    if category:
        cmd += ["-c", category]
    if mime:
        cmd += ["-t", mime]
    for k, v in extras.items():
        flag = "--ez" if isinstance(v, bool) else "--ei" if isinstance(v, int) else "--es"
        cmd += [flag, k, str(v).lower() if isinstance(v, bool) else str(v)]
    if package:
        cmd += ["-p", package]
    out = sh(*cmd)
    if force_play:
        import threading
        def _resume():
            time.sleep(0.7)
            sh("input", "keyevent", "126")
        threading.Thread(target=_resume, daemon=True).start()
    return out


def say_duration(sec):
    h, r = divmod(int(sec), 3600)
    m, s = divmod(r, 60)
    parts = [f"{h} tiếng"] * bool(h) + [f"{m} phút"] * bool(m) + [f"{s} giây"] * bool(s)
    return " ".join(parts)


def _clock(h, m):
    h, m = int(h), int(m)
    buoi = "đêm" if h < 4 or h >= 23 else "sáng" if h < 11 else "trưa" if h < 13 else "chiều" if h < 18 else "tối"
    h12 = 12 if h == 0 else h if h <= 12 else h - 12
    return f"{h12} giờ{'' if m == 0 else ' rưỡi' if m == 30 else f' {m}'} {buoi}"


def set_timer(seconds=60, message="", **_):
    ex = {"android.intent.extra.alarm.LENGTH": int(seconds), "android.intent.extra.alarm.SKIP_UI": True}
    if message:
        ex["android.intent.extra.alarm.MESSAGE"] = message
    start_intent("android.intent.action.SET_TIMER", extras=ex)
    if message:
        return f"Đã hẹn {say_duration(seconds)} nhắc {message}."
    return f"Đã hẹn {say_duration(seconds)}."


def set_alarm(hour=7, minute=0, message="", **_):
    ex = {"android.intent.extra.alarm.HOUR": int(hour), "android.intent.extra.alarm.MINUTES": int(minute),
          "android.intent.extra.alarm.SKIP_UI": True}
    if message:
        ex["android.intent.extra.alarm.MESSAGE"] = message
    start_intent("android.intent.action.SET_ALARM", extras=ex)
    if message:
        return f"Đã đặt báo thức {_clock(hour, minute)} nhắc {message}."
    return f"Đã đặt báo thức {_clock(hour, minute)}."


def show_alarms(**_):
    start_intent("android.intent.action.SHOW_ALARMS")
    return "Danh sách báo thức đây."


def show_timers(**_):
    start_intent("android.intent.action.SHOW_TIMERS")
    return "Bộ hẹn giờ đây."


def device(kind, **kw):
    state.setdefault("devices", []).append(dict(kind=kind, **kw))


def bg(*cmd):
    import threading
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=p.wait, daemon=True).start()
    except OSError:
        pass


def flashlight(on=True, **_):
    state["last_device"] = "flashlight"
    if MODE == "--serve":
        device("torch", on=bool(on))
        bg("termux-torch", "on" if on else "off")
    else:
        sh("termux-torch", "on" if on else "off")
    return random.choice(["Đã bật đèn.", "Đèn sáng rồi nhé."]) if on else random.choice(["Đã tắt đèn.", "Tắt đèn rồi nhé."])


def wifi(on=True, **_):
    state["last_device"] = "wifi"
    (bg if MODE == "--serve" else sh)("termux-wifi-enable", "true" if on else "false")
    return "Đã bật Wi-Fi." if on else "Đã tắt Wi-Fi."


def volume(level=None, delta=None, **_):
    if level is None and delta is None:
        level = 7
    if delta is not None and level is None:
        if MODE == "--serve":
            device("volume", delta=int(delta))
            return "Đã tăng âm lượng." if delta > 0 else "Đã giảm âm lượng."
        cur = next((v for v in json.loads(sh("termux-volume") or "[]") if v.get("stream") == "music"), {})
        level = int(cur.get("volume", 7) * 15 / max(1, cur.get("max_volume", 15))) + int(delta)
    level = max(0, min(15, int(level)))
    if MODE == "--serve":
        device("volume", level=level)
    else:
        sh("termux-volume", "music", str(level))
    if level == 0:
        return "Đã tắt tiếng."
    return "Đã mở tối đa âm lượng." if level == 15 else f"Âm lượng mức {level}."


def open_app(name="", **_):
    key = plain(name).strip()
    matched = key if key in APPS else next((k for k in APPS if k in key), None)
    pkg = APPS.get(matched) if matched else None
    if not pkg:
        return f"Không tìm thấy ứng dụng {name}."
    out = start_intent("android.intent.action.MAIN", package=pkg,
                       category="android.intent.category.LAUNCHER")
    label = APP_LABELS.get(matched) or (name[:1].upper() + name[1:])
    if "Error" in out:
        return f"Máy chưa cài {label}."
    return f"Mở {label}."


def battery(**_):
    b = state.get("battery_from_app") or json.loads(sh("termux-battery-status") or "{}")
    sac = ", đang sạc" if b.get("status") == "CHARGING" else ""
    return f"Pin còn {b.get('percentage')}%{sac}."


def now(**_):
    t = datetime.datetime.now()
    return f"Bây giờ là {_clock(t.hour, t.minute)}."


def today(offset=0, **_):
    t = datetime.datetime.now() + datetime.timedelta(days=int(offset))
    name = {0: "Hôm nay là", 1: "Ngày mai là", 2: "Ngày kia là", -1: "Hôm qua là"}.get(int(offset), "Hôm đó là")
    return f"{name} {WEEKDAY[t.weekday()].lower()}, ngày {t.day} tháng {t.month}."


TET = {2027: (2, 6), 2028: (1, 26), 2029: (2, 13), 2030: (2, 3), 2031: (1, 23), 2032: (2, 11)}


def countdown(event="tet", **_):
    d0 = datetime.date.today()
    if event == "tet":
        days = [datetime.date(y, *md) for y, md in TET.items() if datetime.date(y, *md) >= d0]
        target, name = (days[0] if days else None), "Tết"
    elif event == "noel":
        y = d0.year if d0 <= datetime.date(d0.year, 12, 25) else d0.year + 1
        target, name = datetime.date(y, 12, 25), "Noel"
    else:
        target, name = datetime.date(d0.year + 1, 1, 1), "năm mới"
    if not target:
        return "Mình chưa rõ ngày đó."
    n = (target - d0).days
    return f"Hôm nay là {name} rồi!" if n == 0 else f"Còn {n} ngày nữa là đến {name}."


NOTES = f"{HOME}/notes.txt"


def note_add(text="", **_):
    if not text:
        text = ask("Bạn muốn ghi chú gì?")
    with open(NOTES, "a", encoding="utf-8") as f:
        f.write(f"{datetime.datetime.now():%d/%m %H:%M}\t{text}\n")
    return f"Đã lưu ghi chú: {text}."


def note_read(**_):
    try:
        lines = [l.split("\t", 1)[-1].strip() for l in open(NOTES, encoding="utf-8") if l.strip()]
    except FileNotFoundError:
        lines = []
    if not lines:
        return "Bạn chưa có ghi chú nào."
    last = lines[-3:]
    return "Ghi chú gần đây: " + "; ".join(last) + "."


def speech(rate=1.0, **_):
    device("speech", rate=float(rate))
    return "Mình sẽ nói chậm lại." if rate < 1 else "Mình sẽ nói nhanh hơn."


def say(text="", **_):
    return text


def end(text="", **_):
    state["end"] = True
    return text


def media(key="play", **_):
    if MODE == "--serve":
        device("media", key=key)
    else:
        code = {"play": "126", "pause": "127", "next": "87", "previous": "88"}[key]
        sh("input", "keyevent", code)
    return {"play": "Tiếp tục phát.", "pause": "Đã tạm dừng.", "next": "Chuyển bài tiếp theo.", "previous": "Quay lại bài trước."}[key]


INTENTS = {
    "camera": ("android.media.action.STILL_IMAGE_CAMERA", "Mở máy ảnh.", None, None),
    "video": ("android.media.action.VIDEO_CAMERA", "Mở quay video.", None, None),
    "bluetooth": ("android.settings.BLUETOOTH_SETTINGS",
                  "Mở cài đặt Bluetooth, bạn gạt công tắc giúp mình nhé.", None, None),
    "wifi_settings": ("android.settings.WIFI_SETTINGS", "Mở cài đặt Wi-Fi.", None, None),
    "display": ("android.settings.DISPLAY_SETTINGS", "Mở cài đặt màn hình.", None, None),
    "sound": ("android.settings.SOUND_SETTINGS", "Mở cài đặt âm thanh.", None, None),
    "dnd": ("android.settings.ZEN_MODE_SETTINGS", "Mở chế độ không làm phiền.", None, None),
    "battery_settings": ("android.intent.action.POWER_USAGE_SUMMARY", "Mở cài đặt pin.", None, None),
    "settings": ("android.settings.SETTINGS", "Mở cài đặt.", None, None),
    "navigate": ("android.intent.action.VIEW", "Chỉ đường đến {q}.", "google.navigation:q={u}", None),
    "map_search": ("android.intent.action.VIEW", "Tìm {q} gần đây.", "geo:0,0?q={u}", None),
    "youtube": ("android.intent.action.VIEW", "Tìm {q} trên YouTube.",
                "https://www.youtube.com/results?search_query={u}", "com.google.android.youtube"),
}

YT_CACHE_FILE = f"{HOME}/.cache/yt_cache.json"
_yt_mem = None


def youtube_top(query, timeout=3.0):
    global _yt_mem
    from urllib.parse import quote
    key = plain(query).strip()
    if _yt_mem is None:
        try:
            _yt_mem = json.load(open(YT_CACHE_FILE, encoding="utf-8"))
        except Exception:
            _yt_mem = {}
    if key in _yt_mem:
        v, t = _yt_mem[key]
        return v, t
    url = f"https://www.youtube.com/results?search_query={quote(query)}&sp=EgIQAQ%253D%253D&hl=vi&gl=VN"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
        "Accept-Language": "vi-VN,vi;q=0.9", "Cookie": "CONSENT=YES+1"})
    try:
        page = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
    except Exception:
        return None, None
    m = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page) or re.search(r'"videoId":"([\w-]{11})"', page)
    if not m:
        return None, None
    tail = page[m.end():m.end() + 3000]
    t = re.search(r'"title":\{"runs":\[\{"text":"(.*?)"\}', tail)
    title = json.loads(f'"{t.group(1)}"') if t else None
    vid = m.group(1)
    _yt_mem[key] = [vid, title]
    try:
        os.makedirs(os.path.dirname(YT_CACHE_FILE), exist_ok=True)
        json.dump(_yt_mem, open(YT_CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return vid, title


def intent(what="settings", query="", **_):
    from urllib.parse import quote
    if what == "youtube" and query:
        vid, _ = youtube_top(query)
        if vid:
            start_intent("android.intent.action.VIEW", package="com.google.android.youtube",
                         data=f"https://www.youtube.com/watch?v={vid}", force_play=True)
            return f"Đang phát {query}."
    action, reply, data, pkg = INTENTS[what]
    start_intent(action, package=pkg, data=data.format(u=quote(query)) if data else None,
                 force_play=(what == "youtube"))
    return reply.format(q=query)


def notifications(**_):
    try:
        items = json.loads(sh("termux-notification-list") or "[]")
    except json.JSONDecodeError:
        return "Chưa đọc được thông báo, bạn cấp quyền cho Termux API nhé."
    items = [n for n in items if isinstance(n, dict) and n.get("title")][:3]
    if not items:
        return "Chưa có thông báo mới."
    return " ".join(f"{n['packageName'].split('.')[-1]}: {n['title']}." for n in items)


def share_message(app="", text="", **_):
    app = plain(app or "").strip()
    if app not in CHAT_APPS:
        app = plain(ask("Bạn muốn gửi qua ứng dụng nào?"))
        app = next((a for a in CHAT_APPS if a in app), "")
        if not app:
            return UNSURE
    if not text.strip():
        text = ask("Nội dung tin nhắn là gì?")
        if not text:
            return "Đã huỷ gửi tin nhắn."
    out = start_intent("android.intent.action.SEND", package=APPS[app], mime="text/plain",
                       extras={"android.intent.extra.TEXT": text})
    if "Error" in out:
        return f"Máy chưa cài {app.title()}."
    return f"Đã mở {app.title()}, bạn chọn người nhận nhé."


def web_search(query="", **_):
    url = "https://html.duckduckgo.com/html/?kl=vn-vi&q=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        page = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
    except Exception:
        return "Hiện không có mạng nên mình chưa tra cứu được."
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S)[:3]
    found = "\n".join(html.unescape(re.sub(r"<.*?>", "", s)).strip() for s in snippets)
    if not found:
        return "Không tìm thấy kết quả phù hợp."
    return chat([{"role": "user", "content":
                  f"Kết quả tìm kiếm:\n{found}\n\nChỉ dựa vào kết quả trên, trả lời tự nhiên bằng tiếng Việt "
                  f"trong một hoặc hai câu ngắn gọn để đọc thành tiếng: {query}"}], max_tokens=90)


TOOLS = {
    "say": say, "end": end, "speech": speech, "media": media, "intent": intent, "countdown": countdown,
    "note_add": note_add, "note_read": note_read, "show_alarms": show_alarms, "show_timers": show_timers,
    "set_timer": set_timer, "set_alarm": set_alarm, "flashlight": flashlight, "wifi": wifi,
    "volume": volume, "open_app": open_app, "battery": battery, "time": now, "date": today,
    "notifications": notifications, "share_message": share_message, "web_search": web_search,
}

# ---------------------------------------------------------------- rule router (no model call)

UNIT = {"giay": 1, "phut": 60, "tieng": 3600, "gio": 3600}


def _onoff(p):
    if re.search(r"\btat\b", p):
        return False
    if re.search(r"\b(bat|mo)\b", p):
        return True
    return None


# English app names the recogniser often gets wrong (measured on real recordings): fixed before matching.
APP_FIX = [  # (misheard words without diacritics, correct name)
    (["mep", "san", "go"], "messenger"), (["met", "sen", "go"], "messenger"),
    (["masing"], "messenger"), (["mesing"], "messenger"), (["messager"], "messenger"),
    (["tele", "rang"], "telegram"), (["taylor", "gam"], "telegram"), (["theo", "leo", "rang"], "telegram"),
    (["tealm"], "telegram"), (["telegam"], "telegram"), (["tel"], "telegram"), (["tele"], "telegram"),
    (["da", "lo"], "zalo"), (["da", "bau"], "zalo"), (["gia", "lo"], "zalo"), (["za", "lo"], "zalo"),
    (["jello"], "zalo"), (["dalo"], "zalo"),
]


def fix_apps(o):
    words = o.split()
    pw = [plain(w).strip(",.") for w in words]
    out, i = [], 0
    while i < len(words):
        for pat, rep in APP_FIX:
            if pw[i:i + len(pat)] == pat:
                out.append(rep)
                i += len(pat)
                break
        else:
            out.append(words[i])
            i += 1
    if out and plain(out[0]) in ("alo", "a lo") and len(out) > 2 and plain(out[1]) == "cho":
        out[0] = "zalo"   # "alô cho anh Tuấn là ..." -> Zalo
    return " ".join(out)


LEAD = r"^\s*(?:(?:e|ey|ui|oi|nay|alo|a lo|tro ly oi|tro ly|may oi|ban oi|minh oi|em oi|oke|ok|uh|u|thi|vay|the|mi|vay thi|thoi thi)\s+)+"
TAIL = (r"(?:\s+(?:di|nha|nhe|nhá|coi|voi|ne|nao|ha|hen|mi|nghe|giup tao|giup minh|giup toi|gium tao|gium|giup|"
        r"cai|cho tao|cho minh|cho toi|cho tau|di may|luon|nhanh|tí|ti|chut|xem|thu|lien|ngay|cai nao))+$")
FILL = r"\b(?:cai|gium|giup|giup tao|giup minh|cho tao|cho minh|cho tau|cho toi|coi)\b"
PRON = r"(?:tao|tau|minh|toi|em|con|anh|chi)"


def _mask(o, p, pattern):
    """Blank out (replace with spaces) every match in both the original text o and the stripped text p, keeping positions."""
    for m in reversed(list(re.finditer(pattern, p))):
        a, b = m.span()
        o, p = o[:a] + " " * (b - a) + o[b:], p[:a] + " " * (b - a) + p[b:]
    return o, p


def _tidy(t):
    return re.sub(r"\s+", " ", t).strip(" ,.?!")


def parse_duration(p):
    total = 1800 if re.search(r"\bnua tieng\b", p) else 0
    for n, u, ruoi in re.findall(rf"({NUMWORDS})\s*(giay|phut|tieng|gio)( ruoi)?", p):
        v = vnum(n)
        if v:
            total += v * UNIT[u] + (UNIT[u] // 2 if ruoi else 0)
    return total


def parse_clock(p):
    m = re.search(rf"({NUMWORDS})\s*gio(?:\s*(ruoi)|\s*kem\s*({NUMWORDS})|\s*({NUMWORDS})(?:\s*phut)?)?", p)
    if not m:
        return None
    h = vnum(m.group(1))
    if h is None or h > 24:
        return None
    mi = 30 if m.group(2) else (60 - (vnum(m.group(3)) or 0)) if m.group(3) else (vnum(m.group(4)) or 0) if m.group(4) else 0
    if m.group(3):
        h -= 1
    if re.search(r"\b(chieu|toi)\b", p) and h < 12:
        h += 12
    elif re.search(r"\bdem\b", p):
        h = 0 if h == 12 else (h + 12 if 7 <= h < 12 else h)
    elif re.search(r"\btrua\b", p) and h < 11:
        h += 12
    return h % 24, min(mi, 59)


CALC_OPS = [(r"\b(cong|them|cong voi)\b", "+"), (r"\b(tru|tru di|bot)\b", "-"), (r"\b(nhan|nhan voi|lan)\b", "*"),
            (r"\b(chia|chia cho)\b", "/"), (r"\b(mu)\b", "**")]


def _safe_eval(expr):
    """Evaluate + - * / ** on plain numbers only. No eval(), and limits so "9**9**9" cannot hang the server."""
    import ast
    import operator
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.Pow: operator.pow}

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            x = ev(n.operand)
            return -x if isinstance(n.op, ast.USub) else x
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 64 or abs(a) > 1e6):
                raise ValueError("too big")
            r = ops[type(n.op)](a, b)
            if abs(r) > 1e15:
                raise ValueError("too big")
            return r
        raise ValueError("not arithmetic")

    if len(expr) > 60:
        raise ValueError("too long")
    return ev(ast.parse(expr, mode="eval"))


def calc(p):
    q = re.sub(r"\b(bang may|bang bao nhieu|la bao nhieu|bang|la may|tinh|tinh giup|tinh xem|ket qua|bao nhieu|"
               r"may|giup|gium|tao|minh|toi|cho|xem|thu|nhanh)\b", " ", p)
    q = re.sub(r"\bphan tram\b", " % ", q)
    q = re.sub(NUMWORDS, lambda m: f" {vnum(m.group(0)) if vnum(m.group(0)) is not None else m.group(0)} ", q)
    q = re.sub(r"(\d+)\s*%\s*(cua)?\s*(\d+)", r"(\1*\3/100)", q)
    m = re.fullmatch(r"\s*can bac hai\s*(cua)?\s*(\d+)\s*", q)
    if m:
        return f"{int(m.group(2)) ** 0.5:g}".replace(".", ",")
    for pat, op in CALC_OPS:
        q = re.sub(pat, f" {op} ", q)
    q = re.sub(r"\s+", "", q)
    if not re.fullmatch(r"[\d()*+\-/.]+", q) or not re.search(r"\d[*+\-/]+\(?\d|\d\*\d|\(\d", q):
        return None
    try:
        v = _safe_eval(q)
    except Exception:
        return None
    if isinstance(v, float):
        v = round(v, 4)
        v = int(v) if v == int(v) else v
    return str(v).replace(".", ",")


TALK = [
    (r"(xin )?chao( ban| may| tro ly| em| buoi sang| buoi toi)?|hello|hi|hey", "Chào bạn, mình đang nghe đây.", False),
    (r"(cam|cam) on( nhe| nha| nhieu| ban| may| em)*|thanks|thank you|ok cam on", "Không có gì đâu!", True),
    (r"(may|ban|em) (ten (la )?gi|la ai)|ai day|(may|ban) la gi", "Mình là trợ lý giọng nói chạy trực tiếp trên máy của bạn.", False),
    (r"(may|ban|em) (lam|giup) duoc (nhung )?(gi|viec gi)( cho tao)?|(may|ban) biet lam gi",
     "Mình bật đèn, chỉnh âm lượng, phát nhạc, hẹn giờ, báo thức, ghi chú, nhắn tin, mở ứng dụng, chỉ đường và tra cứu thông tin.", False),
    (r"(gioi|thong minh|hay|tuyet|ngon) (qua|that|lam|ghe)( vay| the)?|(may|ban) gioi (qua|that)", "Cảm ơn bạn nhé!", False),
    (r"(ngu|do|kem) (qua|the|vay|that)|(may|ban) ngu (qua|the|vay)", "Xin lỗi nhé, để mình nghe kỹ hơn.", False),
]
MOOD = [
    (r"\b(chan|buon|o nha buon|chan doi)\b", ["Để mình kể bạn nghe chuyện vui nhé?", "Ra ngoài đi dạo một lát cho khuây khoả đi bạn."]),
    (r"\b(met|buon ngu|nhuc dau)\b", ["Nghỉ ngơi một chút, uống ngụm nước rồi làm tiếp nhé.", "Mệt thì nghỉ sớm đi, mai làm tiếp cũng được."]),
    (r"\b(doi|an gi|an com chua|toi nay an gi)\b", ["Làm bát phở hay bún bò cho ấm bụng đi bạn!", "Mình không biết đói, nhưng bạn đi ăn ngay đi nhé."]),
    (r"\b(hoc mai khong vo|kho qua|khong hieu)\b", ["Chia nhỏ bài ra học từng phần, nghỉ năm phút rồi tiếp tục nhé."]),
    (r"\b(nong|lanh)\b.*\b(qua|ghe|rua|vay)\b", ["Nhớ uống đủ nước và mặc ấm cho hợp thời tiết nhé."]),
    (r"\b(chay duoc roi|ao vai|ngon roi)\b", ["Tuyệt vời!"]),
]
JOKES = [
    "Con hỏi bố: bố ơi, sao máy tính nhà mình chạy chậm thế? Bố bảo: tại nó suy nghĩ nhiều quá, giống con lúc ngồi trong phòng thi.",
    "Thầy hỏi: em hãy cho một ví dụ về sự lạc quan. Trò đáp: dạ, đặt năm cái báo thức lúc năm giờ sáng ạ.",
    "Wi-Fi nhà hàng xóm đặt tên là Đoán mật khẩu đi. Mình đoán cả buổi, hoá ra mật khẩu đúng là Đoán mật khẩu đi.",
    "Điện thoại hết pin thì cắm sạc. Mình hết pin thì đi ngủ, mà ngủ dậy mới nhớ quên cắm sạc điện thoại.",
]
END = (r"(vay |the )?(la )?(duoc|xong) roi( do)?( cam on( nhe| nha)?)?|(ok|oke|u|uh)( duoc roi)?( cam on( nhe| nha)?)?|vay thoi( tat di)?|"
       r"huy( di)?( thoi( khoi)?)?|thoi khoi|tat het( di)?( tao di ngu( day)?)?|(thoi )?di ngu( day)?( chuc ngu ngon)?|chuc ngu ngon|"
       r"thoi|thoi khong can( nua)?|thoi khoi|khong( can)?( nua)?( dau)?|khong co gi( nua)?|het roi|xong roi|"
       r"(ok|oke|duoc)( roi)?( vay)?( la)?( duoc roi)?|vay la (duoc|xong) roi|bye|tam biet|thoi nghi di|im di|thoi im di")


def fast_route(text):
    o = fix_apps(text.strip(" ?.!,").lower())
    p = plain(o)
    apps = "|".join(CHAT_APPS)
    p = re.sub(rf"\b(chan|chen|chang)(\s+)({apps})\b", lambda m: "tren" + " " * (len(m.group(1)) - 4) + m.group(2) + m.group(3), p)
    pm = re.sub(r"[,.!?;:]", " ", p)
    for m in re.finditer(r"\bnhà\b", o):
        pm = pm[:m.start()] + "nhx" + pm[m.end():]
    for m in re.finditer(r"(?<!\w)(chi|rứa|răng|chừ|mạ|tau|chộ)(?!\w)", o):
        rep = {"chi": "gi ", "rứa": "vay", "răng": "sao ", "chừ": "gio", "mạ": "me", "tau": "tao", "chộ": "thay"}[m.group(1)]
        pm = pm[:m.start()] + rep[:m.end() - m.start()].ljust(m.end() - m.start()) + pm[m.end():]
    oc, pc = _mask(o, pm, LEAD)
    oc, pc = _mask(oc, pc, TAIL)
    pc = pc.replace("nhx", "nha")
    core = _tidy(pc)

    if re.fullmatch(END, core):
        return "end", {"text": "Được rồi, cần gì cứ gọi mình nhé."}
    for pat, reply, fin in TALK:
        if re.fullmatch(pat, core):
            return ("end" if fin else "say"), {"text": reply}
    if re.fullmatch(r"(noi|nhac|lap) lai( lan nua| cai)?|ban vua noi gi|may vua noi gi|cai gi co|gi co|hả|ha", core):
        return "say", {"text": state.get("last_reply") or "Mình chưa nói gì cả."}

    if re.search(r"\b(ke|noi)\b.*\b(chuyen cuoi|chuyen vui|gi vui|truyen cuoi)\b|\bchuyen cuoi\b", core):
        return "say", {"text": random.choice(JOKES)}

    if re.search(r"\bnoi\b.*\b(cham|tu tu)\b", core):
        return "speech", {"rate": 0.85}
    if re.search(r"\bnoi\b.*\b(nhanh)\b", core):
        return "speech", {"rate": 1.3}
    if re.search(r"\b(goi dien|goi cho|bam so|goi dt|goi so)\b", core):
        return "say", {"text": "Mình chưa hỗ trợ gọi điện trực tiếp, bạn bấm gọi giúp mình nhé."}
    if re.fullmatch(r"(khong|sai roi|khong phai)( phai)?( cai do| y tao la cai khac| y la cai khac)*|thu lai( lan nua)?|lam lai|noi lai di", core):
        return "say", {"text": "Được, bạn nói lại đi, mình đang nghe."}

    # --- messaging: "nhắn mẹ trên zalo là con đang về", "zalo cho mẹ là ...", "nhắn zalo ..."
    m = re.search(rf"\b({apps})\b", p)
    if m and re.match(r"(mo|bat|vao|xem)\b", core):
        return "open_app", {"name": m.group(1)}
    if m and (core.startswith(m.group(1)) or re.search(r"\b(nhan|gui|noi|bao|nhan tin)\b", p)
              or re.search(rf"\b(tren|qua|bang)\s+({apps})\b", p)):
        app = m.group(1)
        body = re.search(r"\b(la|rang)\s+(.+)$", p)
        text = o[body.start(2):] if body else ""
        if not body:
            after = p[m.end():].strip()
            after = re.sub(r"^(cho\s+[\w ]+?\s+)", "", after) if " cho " in f" {after}" else after
            text = "" if re.fullmatch(r"(cho\s+.+|tin( nhan)?)?", after) else o[len(o) - len(after):]
        return "share_message", {"app": app, "text": text}
    # "nhắn mạ là ..." without an app name: ask which app
    m = re.match(r"\s*(?:nhan|nhan tin|gui tin|bao)\s+(?:cho\s+)?(.+?)\s+(?:la|rang)\s+(.+)$", pc)
    if m:
        return "share_message", {"app": "", "text": _tidy(oc[m.start(2):])}

    r = calc(core)
    if r is not None:
        return "say", {"text": f"Kết quả là {r}."}

    # --- reminders: "nhắc tao X lúc 8 giờ", "nhắc tao X sau 10 phút", "10 phút nữa nhắc tao X"
    if re.search(r"\bnhac\b", pc) and not re.search(r"\bnhac (lai|nhe|nho)\b", pc):
        m = re.search(rf"\bnhac\s+(?:{PRON}\s+)?(?:la\s+)?(.+?)\s*(?:\b(?:luc|vao luc|vao|sau|trong)\b\s+(.+))?$", pc)
        before = re.search(rf"^(.+?)\s+nua\s+nhac\s+(?:{PRON}\s+)?(.+)$", pc)
    else:
        before = None
    m2 = re.search(rf"^(.+?)\s+nua\s+(?:goi|keu|danh thuc|bao)\s+(?:{PRON}\s+)?(?:day|thuc)\b", pc)
    if m2 and parse_duration(m2.group(1)):
        return "set_timer", {"seconds": parse_duration(m2.group(1)), "message": "dậy"}
    if re.search(r"\bnhac\b", pc) and not re.search(r"\bnhac (lai|nhe|nho)\b", pc):
        m = re.search(rf"\bnhac\s+(?:{PRON}\s+)?(?:la\s+)?(.+?)\s*(?:\b(?:luc|vao luc|vao|sau|trong)\b\s+(.+))?$", pc)
        if before and parse_duration(before.group(1)):
            msg = oc[before.start(2):before.end(2)]
            return "set_timer", {"seconds": parse_duration(before.group(1)), "message": _tidy(msg)}
        if m:
            what = _tidy(oc[m.start(1):m.end(1)])
            when = m.group(2) or ""
            if re.search(r"\b(sau|trong)\b", pc) and parse_duration(when):
                return "set_timer", {"seconds": parse_duration(when), "message": what}
            clock = parse_clock(when) if when else None
            if clock:
                return "set_alarm", {"hour": clock[0], "minute": clock[1], "message": what}

    # --- flashlight, wifi
    if re.search(r"\b(toi qua|toi thui|toi om|soi den|can den|chieu den)\b", pc) and not re.search(r"\btat\b", pc):
        return "flashlight", {"on": True}
    if re.search(r"\bden( pin| flash)?\b", pc) and _onoff(pc) is not None:
        return "flashlight", {"on": _onoff(pc)}
    if re.search(r"\b(wifi|wi fi|mang)\b", pc) and _onoff(pc) is not None and "cai dat" not in pc:
        return "wifi", {"on": _onoff(pc)}
    if re.fullmatch(r"(bat|tat|mo)( (no|lai|di|len|cai do|luon))*", core) and state["last_device"]:
        return state["last_device"], {"on": _onoff(core)}

    # --- camera, settings screens
    if re.search(r"\b(quay video|quay phim)\b", pc):
        return "intent", {"what": "video"}
    if re.search(r"\b(chup (anh|hinh)|may anh|camera|selfie|tu suong)\b|\bchup\b.*\b(anh|hinh)\b", pc):
        return "intent", {"what": "camera"}
    if "bluetooth" in pc or "blu tut" in pc:
        return "intent", {"what": "bluetooth"}
    if re.search(r"\b(do sang|man hinh)\b", pc) and re.search(r"\b(chinh|tang|giam|sang|toi|cai dat)\b", pc):
        return "intent", {"what": "display"}
    if re.search(r"\bkhong lam phien\b", pc):
        return "intent", {"what": "dnd"}
    m = re.search(r"\bcai dat\s*(wifi|wi fi|mang|am thanh|pin|man hinh)?", pc)
    if m and re.search(r"\b(mo|vao|xem)\b", pc):
        what = {"wifi": "wifi_settings", "wi fi": "wifi_settings", "mang": "wifi_settings", "am thanh": "sound",
                "pin": "battery_settings", "man hinh": "display"}.get(m.group(1) or "", "settings")
        return "intent", {"what": what}

    # --- maps
    m = re.search(r"(?:\btu\s+.+?\s+)?\b(?:ra|den|toi|ve|vao|di)\s+(.+?)\s+(?:mat|het|di)\s+(?:bao lau|bao xa|may tieng|bao nhieu (phut|tieng))", pc)
    if m:
        return "intent", {"what": "navigate", "query": _tidy(oc[m.start(1):m.end(1)])}
    m = re.search(r"\b(chi duong|duong di|dan duong|di duong nao|duong nao)\s*(?:den|toi|ra|vao|ve|qua)?\s+(.+)$", pc)
    if m:
        q = _tidy(oc[m.start(2):])
        return "intent", {"what": "navigate", "query": q if plain(q) not in ("nha", "") else "home"}
    m = re.search(r"^\s*(?:(?:tim|kiem|o dau co|co|cho tao|chi)\s+)?(.+?)\s+(gan day|gan nhat|quanh day|xung quanh|gan nha)\b", pc)
    if m:
        return "intent", {"what": "map_search", "query": _tidy(oc[m.start(1):m.end(1)])}

    # --- YouTube: "mở youtube tìm X", "bật bài X trên youtube", "xem video X trên youtube"
    if "youtube" in pc:
        m = (re.search(r"youtube\s+(?:tim|kiem|xem|bat|mo|nghe|phat)\s+(?:bai\s+|video\s+)?(.+)$", pc)
             or re.search(r"(?:tim|xem|bat|mo|nghe|phat)\s+(?:bai( hat)?\s+|video\s+|clip\s+)?(.+?)\s+(?:o\s+tren|tren|o|bang)\s+youtube", pc))
        if m:
            g = m.lastindex
            return "intent", {"what": "youtube", "query": _tidy(oc[m.start(g):m.end(g)])}

    # "phát bài lạc trôi", "nghe nhạc sơn tùng", "bật bài hát X" -> play on YouTube
    m = re.search(r"\b(?:phat|bat|mo|nghe|cho nghe|hat)\s+(?:bai hat|bai|nhac|ca khuc)\s+(.+)$", pc)
    if m and not re.fullmatch(r"(tiep|len|lai|di|to len|nho lai|tiep theo|khac|truoc)( .*)?", _tidy(m.group(1))):
        return "intent", {"what": "youtube", "query": _tidy(oc[m.start(1):])}

    # --- media keys (checked before volume; "bật nhạc to lên" is still a volume command)
    vol_words = re.search(r"\b(to|nho|lon|am luong|tieng|be)\b", pc)
    if re.search(r"\b(bai tiep|bai sau|chuyen bai|qua bai|bai khac|next|doi bai|bai ke)\b", pc):
        return "media", {"key": "next"}
    if re.search(r"\b(bai truoc|lui bai|quay lai bai)\b", pc):
        return "media", {"key": "previous"}
    if re.search(r"\b(tam dung|dung nhac|ngung nhac|dung lai|tat nhac|pause|dung phat|dung bai)\b", pc) or core in ("dung", "dung lai"):
        return "media", {"key": "pause"}
    if (re.search(r"\b(phat|tiep tuc|bat|mo|choi|nghe)\b.*\b(nhac|video)\b|\b(nhac|video)\b.*\b(tiep|len)\b|\b(phat tiep|tiep tuc phat|bat tiep|mo tiep|play)\b", pc)
            and not (vol_words and re.search(r"\b(to|nho|lon|be)\b", pc))):
        return "media", {"key": "play"}

    # --- timers, alarms
    if re.search(r"\b(xem|danh sach|kiem tra)\b.*\bbao thuc\b|\bbao thuc\b.*\b(nao|gi)\b", pc):
        return "show_alarms", {}
    if re.search(r"\b(huy|tat|dung|xoa|bo)\b.*\b(hen gio|dem nguoc)\b", pc):
        return "show_timers", {}
    if re.search(r"\b(hen gio|dem nguoc|bam gio|hen)\b", pc) and not re.search(r"\bbao thuc\b", pc):
        total = parse_duration(pc)
        if total:
            return "set_timer", {"seconds": total}
    if re.search(r"\b(bao thuc|danh thuc|goi .*day|keu .*day)\b", pc):
        clock = parse_clock(pc)
        if clock:
            return "set_alarm", {"hour": clock[0], "minute": clock[1]}

    # --- time, date, countdowns, battery
    if re.search(r"\b(bao nhieu ngay|may ngay|bao lau|con may|con bao)\b", pc) or re.search(r"\bden\b.*\b(tet|noel|giang sinh)\b", pc):
        for key, ev in (("tet duong|nam moi", "newyear"), ("tet", "tet"), ("noel|giang sinh", "noel")):
            if re.search(rf"\b({key})\b", pc):
                return "countdown", {"event": ev}
    if re.search(r"\bpin\b", pc) and "den pin" not in pc and "cai dat" not in pc:
        return "battery", {}
    if re.search(r"\b(may gio|gio la may|bay gio la|gio gi|chu may gio|may gio roi)\b", pc):
        return "time", {}
    if re.search(r"\b(thu may|ngay may|ngay bao nhieu|ngay gi|mung may|thang may)\b", pc):
        off = 1 if re.search(r"\b(mai|ngay mai)\b", pc) else 2 if re.search(r"\b(ngay kia|ngay mot)\b", pc) else -1 if re.search(r"\bhom qua\b", pc) else 0
        return "date", {"offset": off} if off else {}

    # --- volume
    m = re.search(rf"\b(?:am luong|volume|loa)\D*?({NUMWORDS})\b", pc)
    if m and vnum(m.group(1)) is not None:
        return "volume", {"level": vnum(m.group(1))}
    if re.search(r"\b(tat tieng|im lang|tat am|che do im lang)\b", pc):
        return "volume", {"level": 0}
    if re.search(r"\b(am luong|tieng|loa|nhac|volume|vang)\b", pc) or re.fullmatch(r"(to|nho|be)( hon| len| lai| xuong| het co| nhat| thoi| bot| ti| chut)*", core):
        if re.search(r"\b(toi da|max|het co|to nhat|lon nhat|cao nhat|full|to het|het muc)\b", pc):
            return "volume", {"level": 15}
        if re.search(r"\b(nho nhat|toi thieu|thap nhat|be nhat)\b", pc):
            return "volume", {"level": 1}
        if re.search(r"\b(to len|lon len|tang|to them|to hon|to ra|cao len)\b", pc) or re.search(r"\b(to|lon)\b.*\blen\b", pc):
            return "volume", {"delta": 3}
        if re.search(r"\b(nho lai|nho xuong|nho di|nho bot|giam|be lai|nho hon|thap xuong|van nho|nho|be|nho thoi)\b", pc):
            return "volume", {"delta": -3}
    if re.search(r"\bto het co\b|\bhet co\b", pc):
        return "volume", {"level": 15}
    if not re.match(r"(mo|vao)\b", core) and ("thong bao" in pc or re.search(r"\b(co tin nhan|ai nhan|co ai nhan|nhan gi|nhan tin gi)\b.*\b(khong|chua|moi)\b", pc)):
        return "notifications", {}

    # --- notes
    if re.search(r"\b(doc|xem|nghe)\b.*\bghi chu\b|\bghi chu\b.*\b(gi|nao)\b|\bda ghi\b.*\bgi\b", pc):
        return "note_read", {}
    m = re.search(r"\b(?:ghi chu|ghi lai|ghi nho|luu lai|nho giup|nho dum|nho gium|note)\s+(?:(?:giup|gium)\s+)?(?:tao|minh|toi|tau)?\s*(?:la|rang)?\s*(.+)$", p)
    if m:
        return "note_add", {"text": _tidy(o[m.start(1):])}

    if re.search(r"\b(tung dong xu|tung xu|sap hay ngua|sap ngua)\b", pc):
        return "say", {"text": random.choice(["Mặt sấp nhé.", "Mặt ngửa nhé."])}
    if re.search(r"\b(xuc xac|xi ngau)\b", pc):
        return "say", {"text": f"Ra mặt {random.randint(1, 6)} nhé."}
    m = re.search(rf"\b(?:chon|lay|random|ngau nhien).*?\btu\s+({NUMWORDS})\s*(?:den|toi)\s+({NUMWORDS})", pc)
    if m and vnum(m.group(1)) is not None and vnum(m.group(2)) is not None:
        a, b2 = sorted((vnum(m.group(1)), vnum(m.group(2))))
        return "say", {"text": f"Số {random.randint(a, b2)} nhé."}

    m = re.match(r"\s*(mo|bat|vao|khoi dong|chay)\s+(ung dung\s+|app\s+)?(.+)", pc)
    if m:
        name = _tidy(re.sub(FILL, " ", plain(oc[m.start(3):])))
        name_o = _tidy(re.sub(r"\b(cái|giùm|giúp|cho tao|cho mình|coi|lên|đi|nha)\b", " ", oc[m.start(3):]))
        name_o = re.split(r"\s+(xem|để|đọc|coi)\s+", name_o)[0]
        return "open_app", {"name": name_o or name}

    m = re.match(r"\s*(tim kiem|tim|tra cuu|tra|google|search|cho .* biet)\s+(tren mang\s+|tren google\s+)?(.+)", pc)
    if m:
        return "web_search", {"query": _tidy(oc[m.start(3):])}
    if re.search(r"\b(bao nhieu do|nhiet do|co mua|troi mua|mua khong|nong khong|lanh khong|troi (the nao|ra sao)|du bao)\b", pc):
        return "web_search", {"query": "thời tiết " + _tidy(oc)}
    if re.search(r"\b(thoi tiet|gia vang|gia xang|ty gia|tin tuc|ket qua (bong da|tran)|lich thi dau|gia .+ bao nhieu|"
                 r"gia|gio mo cua|contest|lich chieu|lich thi|ai la|la ai|nam nao|o dau)\b", pc):
        return "web_search", {"query": _tidy(oc)}

    for pat, replies in MOOD:
        if re.search(pat, core):
            return "say", {"text": random.choice(replies)}
    return None


SYSTEM = """Bạn là trợ lý giọng nói trên điện thoại, nói tiếng Việt tự nhiên, lịch sự, gần gũi và gọn gàng.
Xưng "mình", gọi người dùng là "bạn". Trả lời thẳng vào ý chính bằng 1 câu ngắn tự nhiên như người thật nói chuyện, không vòng vo, không máy móc, không lặp từ "nè" hay "hông".
Nếu yêu cầu cần công cụ thì chọn công cụ. Nếu không thì tool là "none" và reply là câu trả lời ngắn gọn, tự nhiên.
Công cụ: share_message(app, text), web_search(query), set_timer(seconds), set_alarm(hour, minute), open_app(name), none
Ví dụ:
"báo mẹ qua zalo là tối con về muộn" -> {"tool":"share_message","args":{"app":"zalo","text":"tối con về muộn"},"reply":""}
"giá vàng hôm nay bao nhiêu" -> {"tool":"web_search","args":{"query":"giá vàng hôm nay"},"reply":""}
"tối nay ăn gì" -> {"tool":"none","args":{},"reply":"Trời mát thế này làm bát bún bò hoặc phở nóng là hợp nhất."}
"cảm ơn" -> {"tool":"none","args":{},"reply":"Không có gì đâu!"}"""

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
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}
CACHE = {"sys": None, "user_tpl": None}


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


def chat(messages, schema=None, max_tokens=90):
    body = dict(SAMPLING, messages=messages, max_tokens=max_tokens, cache_prompt=True,
                chat_template_kwargs={"enable_thinking": False})
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"schema": schema}}
    return post("/v1/chat/completions", body)["choices"][0]["message"]["content"].strip()


def init_cache():
    """Evaluate the system prompt once and save the KV slot, so each request only restores it."""
    try:
        mark = "@@Q@@"
        full = post("/apply-template", {
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": mark}],
            "add_generation_prompt": True, "chat_template_kwargs": {"enable_thinking": False}})["prompt"]
        before, after = full.split(mark)
        cut = before.rindex("<|im_start|>user")
        CACHE["sys"], CACHE["user_tpl"] = before[:cut], before[cut:] + "{q}" + after
        post("/completion", {"prompt": CACHE["sys"], "n_predict": 0, "cache_prompt": True})
        post("/slots/0?action=save", {"filename": "router_vi.bin"})
        print("(system prompt cached)")
    except Exception as e:
        CACHE["sys"] = None
        print(f"(could not cache the system prompt: {e})")


def route_with_model(text):
    if CACHE["sys"]:
        try:
            post("/slots/0?action=restore", {"filename": "router_vi.bin"})
            prompt = CACHE["sys"] + CACHE["user_tpl"].replace("{q}", text)
            out = post("/completion", dict(SAMPLING, prompt=prompt, n_predict=90,
                                           json_schema=SCHEMA, cache_prompt=True))
            return json.loads(out["content"])
        except Exception:
            pass
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]
    return json.loads(chat(msgs, SCHEMA))


def handle(text):
    t0 = time.time()
    route, path = fast_route(text), "nhanh"
    reply = ""
    if route is None:
        path = "model"
        try:
            plan = route_with_model(text)
        except Exception as e:
            return f"Có lỗi rồi: {e}"
        name = plan.get("tool", "none")
        route = (name, plan.get("args") or {}) if name in TOOLS else None
        reply = plan.get("reply") or "Ừ."
    if route:
        name, args = route
        try:
            reply = TOOLS[name](**(args if isinstance(args, dict) else {}))
        except TypeError:
            reply = "Mình chưa nghe đủ thông tin."
        except Exception as e:
            reply = f"Không làm được: {e}"
    print(f"  ({time.time() - t0:.1f}s, {path}, {route[0] if route else 'chat'})")
    return reply

# ---------------------------------------------------------------- listening and speaking

REC_OGG = f"{HOME}/.cache/rec.ogg"


def _levels(path):
    """Decode what has been recorded so far (Ogg/Opus can be read while still recording); return the level of every 0.1 s."""
    from array import array
    r = subprocess.run(["ffmpeg", "-loglevel", "quiet", "-i", path, "-ac", "1", "-ar", "8000",
                        "-f", "s16le", "-"], capture_output=True, timeout=5)
    a = array("h")
    a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    return [math.sqrt(sum(x * x for x in a[i:i + 800]) / 800) for i in range(0, len(a) - 799, 800)]


def _record_auto(max_s=12.0, tail_s=0.9, wait_s=5.0):
    """Start listening right away and stop by itself once you have finished talking (~0.9 s of silence)."""
    for f in (REC_OGG, WAV):
        if os.path.exists(f):
            os.remove(f)
    sh("termux-microphone-record", "-f", REC_OGG, "-e", "opus", "-r", "48000", "-b", "96",
       "-c", "1", "-l", str(int(max_s) + 1))
    t0 = time.time()
    while time.time() - t0 < 4 and not (os.path.exists(REC_OGG) and os.path.getsize(REC_OGG) > 600):
        time.sleep(0.05)
    print("  >>> Speak now (stops when you finish)")
    t0, spoke, ok = time.time(), False, True
    while time.time() - t0 < max_s:
        time.sleep(0.25)
        lv = _levels(REC_OGG)
        if len(lv) < 5:
            if time.time() - t0 > 1.5:      # this phone cannot record Opus: fall back to Enter-to-stop
                ok = False
                break
            continue
        floor = max(150.0, sorted(lv[:5])[2])
        thr = max(3.5 * floor, 500.0)
        loud = [i for i, v in enumerate(lv) if v > thr]
        if loud:
            spoke = True
            if len(lv) - 1 - loud[-1] >= tail_s * 10 and len(loud) >= 3:
                break
        elif time.time() - t0 > wait_s:
            break
    sh("termux-microphone-record", "-q")
    if not ok:
        return None
    if not spoke:
        print("  (heard nothing)")
        return False
    last, t1 = -1, time.time()
    while time.time() - t1 < 3:
        size = os.path.getsize(REC_OGG)
        if size == last:
            break
        last = size
        time.sleep(0.2)
    sh("ffmpeg", "-y", "-loglevel", "error", "-i", REC_OGG, "-af", "highpass=f=80",
       "-ar", "16000", "-ac", "1", WAV)
    return os.path.exists(WAV)


def record(seconds=None, auto=False):
    if auto and not seconds:
        r = _record_auto()
        if r is not None:
            return r
        print("  (auto-stop not supported here, press Enter to stop)")
    for f in (REC, WAV):
        if os.path.exists(f):
            os.remove(f)
    os.makedirs(os.path.dirname(REC), exist_ok=True)
    # Record at 44.1 kHz, 128 kbps: low-bitrate 16 kHz AAC distorts speech and raises recognition errors.
    sh("termux-microphone-record", "-f", REC, "-e", "aac", "-r", "44100", "-b", "128",
       "-c", "1", "-l", str(seconds or 0))
    # Wait until the recording file actually starts growing (the mic is live) before prompting.
    t0 = time.time()
    while time.time() - t0 < 4:
        if os.path.exists(REC) and os.path.getsize(REC) > 1500:
            break
        time.sleep(0.1)
    time.sleep(0.3)
    print("  >>> Speak now")
    if seconds:
        time.sleep(seconds + 0.5)
    else:
        input("  listening... [Enter to stop] ")
        sh("termux-microphone-record", "-q")
    # Wait until the file is fully closed (size stops changing), otherwise ffmpeg reads a partial file.
    last, t0 = -1, time.time()
    while time.time() - t0 < 4:
        size = os.path.getsize(REC) if os.path.exists(REC) else 0
        if size > 0 and size == last:
            break
        last = size
        time.sleep(0.3)
    err = sh("ffmpeg", "-y", "-loglevel", "error", "-i", REC, "-af", "highpass=f=80",
             "-ar", "16000", "-ac", "1", WAV)
    if not os.path.exists(WAV):
        print(f"  (recording failed: file is {os.path.getsize(REC) if os.path.exists(REC) else 0} bytes; {err[:200]})")
        return False
    return True


def transcribe(model=STT_MODEL, threads=8, hint=True):
    # Whisper always processes a 30 s window by default. Commands are only a few seconds long, so shrink
    # the window to the real length (50 frames per second) and the encoder runs much faster.
    secs = max(1.0, (os.path.getsize(WAV) - 44) / 32000)
    ctx = min(1500, int(secs * 50) + 64)
    out = f"{HOME}/.cache/stt_out"
    subprocess.run([WHISPER, "-m", model, "-f", WAV, "-l", "vi", "-t", str(threads),
                    "-nt", "-np", "-bs", "5", "-bo", "5", "-ac", str(ctx), "-otxt", "-of", out]
                   + (["--prompt", STT_HINT] if hint else []),
                   capture_output=True, timeout=60)
    try:
        return " ".join(open(out + ".txt", encoding="utf-8", errors="replace").read().split())
    except FileNotFoundError:
        return ""


def _zip_file(prefix):
    hits = sorted((f for f in os.listdir(ZIP) if f.startswith(prefix) and f.endswith(".onnx")),
                  key=lambda f: "int8" not in f)
    return f"{ZIP}/{hits[0]}"


def transcribe_zip():
    """Zipformer-vi (sherpa-onnx): 15.7% WER on the personal test set versus 37.6% for PhoWhisper."""
    r = subprocess.run([SHERPA, f"--tokens={ZIP}/tokens.txt", f"--encoder={_zip_file('encoder')}",
                        f"--decoder={_zip_file('decoder')}", f"--joiner={_zip_file('joiner')}",
                        "--num-threads=4", "--decoding-method=modified_beam_search", WAV],
                       capture_output=True, timeout=60)
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    m = re.findall(r'"text"\s*:\s*"(.*?)"', out)
    return m[-1].strip() if m else ""


STTD = f"{HOME}/sherpa-onnx/build/bin/stt-daemon"
_sttd = None


def transcribe_daemon():
    """Keep Zipformer loaded in RAM (stt-daemon), which saves seconds of model loading per request."""
    global _sttd
    if _sttd is None or _sttd.poll() is not None:
        _sttd = subprocess.Popen([STTD, _zip_file("encoder"), _zip_file("decoder"), _zip_file("joiner"),
                                  f"{ZIP}/tokens.txt", str(min(4, N_CORES)), "modified_beam_search"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
        line = _sttd.stdout.readline()
        if "READY" not in line:
            _sttd = None
            return transcribe_zip()
    _sttd.stdin.write(WAV + "\n")
    _sttd.stdin.flush()
    parts = _sttd.stdout.readline().rstrip("\n").split("\t")
    text = parts[0].strip()
    try:   # confidence: mean and minimum token log-probability
        state["stt_conf"] = (text.lower(), float(parts[1]), float(parts[2]))
    except (IndexError, ValueError):
        state["stt_conf"] = (text.lower(), 0.0, 0.0)
    return text


def transcribe_daemon_warm():
    """Load the model up front so the first request is fast too."""
    import array
    import wave
    silent = f"{HOME}/.cache/silence.wav"
    with wave.open(silent, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(array.array("h", [0] * 8000).tobytes())
    global WAV
    keep, WAV = WAV, silent
    try:
        transcribe_daemon()
    finally:
        WAV = keep


def best_transcribe():
    if os.path.isdir(ZIP) and os.path.exists(STTD):
        return transcribe_daemon().lower()
    if os.path.exists(SHERPA) and os.path.isdir(ZIP):
        return transcribe_zip().lower()
    return transcribe()


def listen(seconds=None, auto=True):
    if not record(seconds, auto=auto):
        return ""
    t0 = time.time()
    text = best_transcribe()
    print(f"  (nghe: {time.time() - t0:.1f}s)")
    return text


TTS_DIR = os.environ.get("TTS_DIR") or next(
    (d for d in (f"{HOME}/models/vieneu-voice", f"{HOME}/models/vieneu-bantoi") if os.path.isdir(d)),
    f"{HOME}/models/vieneu-voice")


def _tts_heads():
    """Speaker heads exported by tts/export_phone_tts.py (older exports used heads_bantoi.bin)."""
    return next((f for f in (f"{TTS_DIR}/heads.bin", f"{TTS_DIR}/heads_bantoi.bin") if os.path.exists(f)), None)
TTSD = f"{HOME}/sherpa-onnx/build/bin/tts-daemon"
TTS_BANK = f"{TTS_DIR}/bank"
TTS_DYN = f"{HOME}/.cache/tts_dyn"
_ttsd = None
_tts_enc = None
_g2p_lib = None
_g2p_h = None
_tts_lock = None


def _ensure_tts_lock():
    global _tts_lock
    if _tts_lock is None:
        import threading
        _tts_lock = threading.Lock()
    return _tts_lock


def _init_g2p_and_bpe():
    global _tts_enc, _g2p_lib, _g2p_h
    if _tts_enc is not None and _g2p_h is not None:
        return True
    tok_p = f"{TTS_DIR}/tokenizer.json"
    so_p = f"{TTS_DIR}/libsea_g2p_rs.so"
    bin_p = f"{TTS_DIR}/sea_g2p.bin"
    if not (os.path.exists(tok_p) and os.path.exists(so_p) and os.path.exists(bin_p)):
        return False
    import ctypes
    if _g2p_h is None:
        lib = ctypes.CDLL(so_p)
        lib.sea_g2p_open.argtypes = [ctypes.c_char_p]
        lib.sea_g2p_open.restype = ctypes.c_void_p
        lib.sea_g2p_phonemize.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.sea_g2p_phonemize.restype = ctypes.c_void_p
        lib.sea_g2p_string_free.argtypes = [ctypes.c_void_p]
        lib.sea_g2p_string_free.restype = None
        h = lib.sea_g2p_open(bin_p.encode("utf-8"))
        if not h:
            return False
        _g2p_lib, _g2p_h = lib, h
    if _tts_enc is None:
        tj = json.load(open(tok_p, encoding="utf-8"))
        vocab = tj["model"]["vocab"]
        added = {a["content"]: a["id"] for a in tj["added_tokens"]}
        ranks = {tuple(m.split(" ")) if isinstance(m, str) else tuple(m): i for i, m in enumerate(tj["model"]["merges"])}
        bs = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
        cs = bs[:]
        n = 0
        for b in range(256):
            if b not in bs:
                bs.append(b)
                cs.append(256 + n)
                n += 1
        b2u = {b: chr(c) for b, c in zip(bs, cs)}
        pat = re.compile(r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\w]?[^\W\d_]+|\d| ?[^\s\w]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+")
        add_pat = re.compile("(" + "|".join(re.escape(k) for k in sorted(added, key=len, reverse=True)) + ")")

        def bpe_word(token):
            word = tuple(token)
            while len(word) > 1:
                best = None
                for i in range(len(word) - 1):
                    pair = (word[i], word[i + 1])
                    rk = ranks.get(pair)
                    if rk is not None and (best is None or rk < best[0]):
                        best = (rk, pair)
                if best is None:
                    break
                f0, s0 = best[1]
                nw, i = [], 0
                while i < len(word):
                    if i < len(word) - 1 and word[i] == f0 and word[i + 1] == s0:
                        nw.append(f0 + s0)
                        i += 2
                    else:
                        nw.append(word[i])
                        i += 1
                word = tuple(nw)
            return word

        def enc(s):
            out = []
            for seg in add_pat.split(s):
                if not seg:
                    continue
                if seg in added:
                    out.append(added[seg])
                    continue
                for piece in pat.findall(unicodedata.normalize("NFC", seg)):
                    for sub in bpe_word("".join(b2u[b] for b in piece.encode("utf-8"))):
                        out.append(vocab.get(sub, 43))
            return out
        _tts_enc = enc
    return True


def _phonemize_vi(text):
    import ctypes
    ptr = _g2p_lib.sea_g2p_phonemize(_g2p_h, text.encode("utf-8"), 1)
    if not ptr:
        return ""
    try:
        return ctypes.cast(ptr, ctypes.c_char_p).value.decode("utf-8", "replace")
    finally:
        _g2p_lib.sea_g2p_string_free(ptr)


def _frame_cap(ph):
    stripped = re.sub(r"<\|[^|]+\|>|\s+", "", ph or "")
    eff = len(stripped)
    cap = 24 + eff * 2
    syl = max(1, len(re.findall(r"[ˈˌ]", ph or "")))
    if syl <= 4 and eff <= 24 * syl:
        cap = min(cap, 17 + 6 * (syl - 1))
    return max(16, min(300, cap))


def _split_tts_chunks(text, max_len=200):
    parts = [s.strip() for s in re.split(r"(?<=[.!?…;])\s+|\n+", text.strip()) if s.strip()]
    out = []
    for s in parts:
        if len(s) <= max_len:
            out.append(s)
        else:
            cur = ""
            for clause in re.split(r"(?<=,)\s+", s):
                if cur and len(cur) + 1 + len(clause) > max_len:
                    out.append(cur)
                    cur = clause
                else:
                    cur = f"{cur} {clause}".strip() if cur else clause
            if cur:
                out.append(cur)
    return out or ([text.strip()] if text.strip() else [])


def _ensure_ttsd():
    global _ttsd
    if not (os.path.exists(TTSD) and _tts_heads()):
        return None
    if not _init_g2p_and_bpe():
        return None
    if _ttsd is None or _ttsd.poll() is not None:
        import shutil
        cmd = [TTSD, TTS_DIR, str(max(1, min(2, len(BIG_CORES) or 2)))]
        if BIG_CORES and shutil.which("taskset"):      # keep TTS on the fast cores
            cmd = ["taskset", "-c", ",".join(map(str, BIG_CORES[:2]))] + cmd
        _ttsd = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ready = _ttsd.stdout.readline()
        if b"READY" not in ready:
            _ttsd = None
            return None
    return _ttsd


def _tts_key(text):
    import hashlib
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]


def _tts_lookup_cache(text):
    key = _tts_key(text)
    bp = f"{TTS_BANK}/{key}.pcm"
    if os.path.exists(bp):
        return open(bp, "rb").read(), 24000
    dp = f"{TTS_DYN}/{key}.pcm"
    if os.path.exists(dp):
        return open(dp, "rb").read(), 48000
    return None, 0


def _tts_save_dyn(text, pcm_bytes):
    if not pcm_bytes:
        return
    try:
        os.makedirs(TTS_DYN, exist_ok=True)
        files = sorted((os.path.join(TTS_DYN, f) for f in os.listdir(TTS_DYN) if f.endswith(".pcm")),
                       key=lambda p: os.path.getmtime(p))
        while len(files) >= 80:
            os.remove(files.pop(0))
        with open(f"{TTS_DYN}/{_tts_key(text)}.pcm", "wb") as f:
            f.write(pcm_bytes)
    except Exception:
        pass


def tts_iter_chunks(text):
    import struct
    with _ensure_tts_lock():
        proc = _ensure_ttsd()
        if proc is None:
            return
        chunks = _split_tts_chunks(text)
        full = bytearray()
        for ci, ch_text in enumerate(chunks):
            ph = _phonemize_vi(ch_text)
            if not ph:
                continue
            ids = _tts_enc(ph)
            if not ids:
                continue
            cap = _frame_cap(ph)
            line = f"{cap} " + " ".join(map(str, ids)) + "\n"
            proc.stdin.write(line.encode("utf-8"))
            proc.stdin.flush()
            while True:
                hdr = proc.stdout.read(4)
                if not hdr or len(hdr) < 4:
                    break
                nb = struct.unpack("<I", hdr)[0]
                if nb == 0:
                    break
                pcm = proc.stdout.read(nb)
                if pcm:
                    full.extend(pcm)
                    yield pcm
            if ci + 1 < len(chunks):
                pad = b"\x00\x00" * 5760
                full.extend(pad)
                yield pad
        if full:
            _tts_save_dyn(text, bytes(full))


def speak(text, wait=False):
    if not text or not text.strip():
        return
    pcm, sr = _tts_lookup_cache(text)
    if pcm is None:
        pieces = list(tts_iter_chunks(text))
        if pieces:
            pcm, sr = b"".join(pieces), 48000
    if pcm:
        import wave
        out_wav = f"{HOME}/.cache/tts_play.wav"
        os.makedirs(os.path.dirname(out_wav), exist_ok=True)
        with wave.open(out_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes((b"\x00\x00" * (sr * 3 // 100)) + pcm)
        cmd = ["termux-media-player", "play", out_wav]
        if wait:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(len(pcm) / 2.0 / sr + 0.15)
        else:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    cmd = ["termux-tts-speak", "-l", "vi", "-e", TTS_ENGINE, text]
    (subprocess.run if wait else subprocess.Popen)(cmd)


def ask(question):
    if MODE == "--serve":
        answers = state.setdefault("answers", [])
        if answers:
            return answers.pop(0)
        raise NeedInput(question)
    print("Vivi:", question)
    if MODE in ("--voice", "--once"):
        speak(question, wait=True)
        ans = listen()
        print("You:", ans)
        return ans.strip()
    return input("You: ").strip()


def stt_test():
    print("Say one sentence, for example: 'nhắn mẹ trên Zalo là tối con về muộn'")
    input("[Enter to start] ")
    record(auto=True)
    if os.path.exists(SHERPA) and os.path.isdir(ZIP):
        t0 = time.time()
        print(f"zipformer-vi: {transcribe_zip()!r}  ({time.time() - t0:.1f}s)")
    for name in ("phowhisper-base-q8.bin",):
        model = f"{HOME}/models/{name}"
        if not os.path.exists(model):
            continue
        for hint in (True, False):
            t0 = time.time()
            text = transcribe(model, 8, hint)
            print(f"{name} {'with prompt' if hint else 'no prompt'}: {text!r}  ({time.time() - t0:.1f}s)")


# ---------------------------------------------------------------- recording your own voice for fine-tuning

def make_sentences():
    import random
    rnd = random.Random(7)
    who = ["mẹ", "bố", "anh Tuấn", "chị Hoa", "Hùng", "bà", "em Lan", "thầy"]
    apps = ["Zalo", "Messenger", "Telegram"]
    msgs = ["tối con về muộn", "con đang về", "mai gặp nhé", "con ăn cơm rồi", "chút nữa gọi lại",
            "con đến nơi rồi", "đang bận học", "nhớ mua sữa nhé", "chúc ngủ ngon", "con thi xong rồi"]
    nums = ["một", "hai", "ba", "năm", "mười", "mười lăm", "hai mươi", "ba mươi", "bốn mươi lăm"]
    out = []
    for _ in range(40):
        out.append(rnd.choice([
            f"Nhắn {rnd.choice(who)} trên {rnd.choice(apps)} là {rnd.choice(msgs)}.",
            f"{rnd.choice(apps)} cho {rnd.choice(who)} là {rnd.choice(msgs)}.",
            f"Gửi {rnd.choice(apps)} cho {rnd.choice(who)} là {rnd.choice(msgs)}.",
            f"Báo {rnd.choice(who)} qua {rnd.choice(apps)} là {rnd.choice(msgs)}."]))
    for _ in range(20):
        out.append(rnd.choice([f"Hẹn giờ {rnd.choice(nums)} phút.", f"Hẹn giờ {rnd.choice(nums)} giây.",
                               "Hẹn giờ một tiếng rưỡi.", "Hẹn giờ nửa tiếng."]))
    for _ in range(15):
        h = rnd.choice(["năm", "sáu", "bảy", "tám", "chín", "mười"])
        out.append(rnd.choice([f"Đặt báo thức {h} giờ sáng.", f"Báo thức {h} giờ rưỡi.",
                               f"Báo thức {h} giờ tối.", f"Đánh thức mình lúc {h} giờ ba mươi."]))
    out += ["Bật đèn pin.", "Tắt đèn pin.", "Tắt nó đi.", "Bật lại.", "Bật wifi.", "Tắt wifi.",
            "Pin còn bao nhiêu.", "Mấy giờ rồi.", "Hôm nay thứ mấy.", "Âm lượng năm.", "Tắt tiếng.",
            "Đọc thông báo.", "Mở YouTube.", "Mở Zalo.", "Mở Messenger.", "Mở TikTok.", "Mở camera nè.",
            "Cài đặt nè.", "Mở bản đồ.", "Mở Facebook.", "Tìm kiếm giá vàng hôm nay.",
            "Thời tiết Huế ngày mai thế nào.", "Thời tiết Đà Nẵng hôm nay.", "Tra cứu lịch thi.",
            "Chán quá.", "Cảm ơn nhé.", "Kể chuyện cười đi.", "Mệt quá đi mất.", "Chào buổi sáng.",
            "Hôm nay mình nên làm gì."]
    # Everyday phrasing, written out in full the way it is read aloud.
    out += ["Giờ làm gì tiếp đây.", "Cái này chạy ở đâu vậy.", "Tải xong rồi, giờ làm gì.",
            "Sao nó chạy chậm thế nhỉ.", "Mày gửi lại file cho tao đi.", "Ảo vãi, chạy được rồi.",
            "Thôi để mai làm tiếp.", "Nhưng mà sao nó không gửi tin nhắn.",
            "Có cách nào nhanh hơn không.", "Tao nghĩ nên đổi sang tiếng Việt.",
            "Mệt vãi, làm mãi không xong.", "Có cần bật cái này không.", "Tốn bao nhiêu dung lượng vậy.",
            "Ê, hôm nay có lịch gì không.", "Mai mấy giờ thi nhỉ.", "Nhắc tao uống nước sau một tiếng.",
            "Bật nhạc lên đi.", "Tắt hết đi, tao đi ngủ đây.", "Chán quá, kể gì đó nghe đi.",
            "Mở cái Zalo lên cho tao.", "Nhắn mẹ là tối nay con không về ăn cơm.",
            "Gọi điện cho bố hộ cái.", "Giá vàng nhẫn hôm nay bao nhiêu.",
            "Thời tiết ở Hội An hôm nay thế nào.", "Từ đây ra Huế mất bao lâu.",
            "Đặt báo thức sáu giờ sáng mai giúp tao.", "Hẹn giờ hai mươi phút để học bài.",
            "Pin còn nhiêu đó.", "Mấy giờ rồi mày.", "Codeforces tối nay có contest không.",
            "Tra giúp tao lịch thi cuối kỳ.", "Bật wifi lên cái.", "Sao nghe không chuẩn vậy.",
            "Thử lại lần nữa xem.", "Ok được rồi, cảm ơn nhé.", "Ừ, làm luôn đi.",
            "Không, không phải cái đó.", "Đúng rồi, gửi đi.", "Hủy đi, thôi khỏi.",
            "Mở YouTube bật nhạc chill đi.",
            # Central Vietnamese dialect
            "Chừ mấy giờ rồi.", "Răng hắn chạy chậm rứa.", "Mở cái ni lên.", "Tau nỏ biết nữa.",
            "Mi nhắn mạ là con về rồi.", "Rứa thôi, tắt đi.", "Đi mô đó.", "Hẹn giờ cho tau năm phút.",
            "Ăn cơm chưa rứa.", "Bật đèn lên coi."]
    return out



def make_casual():
    """Second round: 300 casual everyday sentences and natural commands, including Central Vietnamese dialect."""
    import random
    rnd = random.Random(2026)
    lines = [
        "Ê mày ơi bật cái đèn pin lên coi.", "Tắt cái đèn đi chói mắt quá.", "Hẹn cho tao mười phút với.",
        "Đặt giùm cái báo thức năm giờ rưỡi sáng.", "Mấy giờ rồi ta.", "Pin còn nhiều không mày.",
        "Mở giùm cái YouTube.", "Mở TikTok lên lướt tí.", "Vào Zalo xem có ai nhắn không.",
        "Bật wifi lên cái mạng chậm quá.", "Tắt wifi đi cho đỡ tốn pin.", "Vặn nhỏ âm lượng xuống.",
        "Cho âm lượng lên mười.", "Im lặng đi, tao đang học.", "Hôm nay thứ mấy vậy mày.",
        "Mai là ngày bao nhiêu nhỉ.", "Tra giúp tao thời tiết Hà Nội.", "Ngoài trời có mưa không.",
        "Giá vàng hôm nay tăng hay giảm.", "Tỷ giá đô hôm nay bao nhiêu.", "Kết quả bóng đá tối qua thế nào.",
        "Tìm quán phở gần đây.", "Codeforces có contest nào sắp tới không.", "Đọc thông báo mới cho tao nghe.",
        "Có tin nhắn gì mới không.", "Chụp cho tao cái ảnh.", "Mở máy ảnh lên.", "Mở bản đồ đường về nhà.",
        "Từ trường ra sân bay mất bao lâu.", "Nhắc tao nộp bài lúc tám giờ tối.",
        "Hẹn giờ bốn mươi lăm phút để ngủ trưa.", "Bấm giờ ba phút luộc trứng.", "Thôi hủy hẹn giờ đi.",
        "Đèn sáng quá, tắt bớt đi.", "Cảm ơn mày nhé.", "Ok vậy là được rồi.", "Ừ đúng rồi đó.",
        "Không phải, ý tao là cái khác.", "Nói lại lần nữa đi.", "Nói chậm thôi tao nghe không kịp.",
        "Mày làm được những gì.", "Mày tên là gì.", "Kể tao nghe chuyện gì vui đi.", "Buồn ngủ quá trời luôn.",
        "Đói bụng quá, ăn gì giờ.", "Nay mệt vãi chưởng.", "Học mãi không vô đầu.", "Chán đời ghê.",
        "Thôi đi ngủ đây, chúc ngủ ngon.", "Chào buổi tối nha.", "Sáng nay trời lạnh ghê.",
        "Nhạc gì nghe cho dễ ngủ.", "Bật bài nào chill chill đi.", "Mai mấy giờ có lớp nhỉ.",
        "Tuần sau thi giải tích rồi.", "Nhắc tao gọi cho mẹ lúc chín giờ.", "Tối nay ăn gì đây ta.",
        "Ra quán cà phê ngồi học không.", "Gửi cho tao cái link đó đi.", "Ghi chú lại giúp tao cái này.",
        # Central Vietnamese dialect
        "Chừ mấy giờ rồi mi.", "Răng mạng chậm rứa hè.", "Bật cái đèn lên coi, tối om rồi.",
        "Tắt cái đèn ni đi.", "Hẹn giờ cho tau mười lăm phút.", "Mở cái Zalo lên tau coi.",
        "Mạ có nhắn chi không.", "Nhắn mạ là tối ni con về trễ.", "Ăn cơm chưa rứa.", "Đi mô đó mi.",
        "Tau nỏ biết mô.", "Rứa là được rồi.", "Răng hắn không chạy hè.", "Trời ni nóng rứa.",
        "Mai đi Huế không mi.", "Ở nhà buồn chết đi được.", "Răng hôm ni mệt rứa.", "Chộ chưa, chạy được rồi tề.",
        "Coi giúp tau thời tiết Huế.", "Giá vàng hôm ni răng.",
    ]
    who = ["mẹ", "mạ", "bố", "ba", "anh Tuấn", "chị Hoa", "Hùng", "Nam", "em Lan", "bà nội", "thằng Khoa",
           "cái Linh", "cô chủ nhiệm", "nhóm học", "bạn cùng phòng"]
    apps = ["Zalo", "Messenger", "Telegram", "Zalo", "Messenger"]
    msgs = ["tối nay về muộn nha", "đang trên đường về", "chút nữa gọi lại", "đã ăn cơm chưa",
            "mai nhớ dậy sớm", "tao tới nơi rồi", "đợi tao năm phút", "đang kẹt xe", "lát qua lấy đồ nhé",
            "nhớ mang ô theo", "học xong chưa", "cuối tuần về quê không", "gửi tao bài tập với",
            "mai đi ăn lẩu không", "tao quên ví ở phòng rồi", "đừng chờ cơm nhé", "chúc mừng sinh nhật nha",
            "trời mưa to lắm đó", "gọi lại cho tao với", "thi xong rồi nhé"]
    forms = ["Nhắn {w} trên {a} là {m}.", "{a} cho {w} là {m}.", "Gửi {a} cho {w} là {m}.",
             "Báo {w} qua {a} là {m}.", "Nhắn {a} cho {w} bảo là {m}.", "Ê nhắn {w} qua {a} là {m} nha."]
    nums = ["một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười", "mười lăm",
            "hai mươi", "hai lăm", "ba mươi", "bốn lăm", "chín mươi"]
    timers = ["Hẹn giờ {n} phút.", "Hẹn cho tao {n} phút nha.", "Đếm ngược {n} giây.", "Bấm giờ {n} phút giúp tao.",
              "Hẹn giờ {n} phút để học bài.", "Hẹn {n} phút rồi gọi tao dậy."]
    hours = ["năm", "sáu", "bảy", "tám", "chín", "mười", "mười một", "mười hai"]
    alarms = ["Báo thức {h} giờ sáng mai.", "Đặt báo thức {h} giờ rưỡi.", "Gọi tao dậy lúc {h} giờ.",
              "Báo thức {h} giờ tối nhắc tao học.", "Đánh thức tao {h} giờ mười lăm.", "Đặt cái báo thức {h} giờ nha."]
    opens = ["Mở {x}.", "Mở giùm cái {x}.", "Vào {x} cái.", "Bật {x} lên.", "Mở {x} lên coi."]
    appnames = ["YouTube", "Zalo", "Messenger", "TikTok", "Facebook", "Instagram", "Spotify", "Chrome",
                "Gmail", "bản đồ", "máy ảnh", "cài đặt", "đồng hồ", "máy tính", "ghi chú", "lịch"]
    searches = ["Tra giúp {q}.", "Tìm trên mạng {q}.", "Search {q} giùm.", "Cho tao biết {q}.", "{q} vậy mày."]
    qs = ["thời tiết Đà Nẵng hôm nay", "giá xăng hôm nay", "lịch chiếu phim tối nay", "tỷ số trận Việt Nam",
          "giá iPhone mới nhất", "giờ mở cửa thư viện", "bánh mì gần đây", "tin tức hôm nay",
          "lịch thi đấu bóng đá tuần này", "thời tiết Huế cuối tuần"]
    out = list(lines)
    seen = set(out)
    def add(s):
        if s not in seen:
            seen.add(s); out.append(s)
    while len(out) < 300:
        k = rnd.random()
        if k < 0.38:
            add(rnd.choice(forms).format(w=rnd.choice(who), a=rnd.choice(apps), m=rnd.choice(msgs)))
        elif k < 0.55:
            add(rnd.choice(timers).format(n=rnd.choice(nums)))
        elif k < 0.68:
            add(rnd.choice(alarms).format(h=rnd.choice(hours)))
        elif k < 0.84:
            add(rnd.choice(opens).format(x=rnd.choice(appnames)))
        else:
            add(rnd.choice(searches).format(q=rnd.choice(qs)))
    rnd.shuffle(out)
    return out[:300]


def _segments(wav, noise, dur):
    """Find the speech segments with ffmpeg silencedetect."""
    log = sh("ffmpeg", "-i", wav, "-af", f"silencedetect=noise={noise}dB:d={dur}", "-f", "null", "-",
             timeout=60)
    total = (os.path.getsize(wav) - 44) / 32000
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    segs, cur = [], 0.0
    for a, b in zip(starts, ends + [total]):
        if a - cur > 0.35:
            segs.append((max(0, cur - 0.15), a + 0.15))
        cur = b
    if total - cur > 0.35:
        segs.append((max(0, cur - 0.15), total))
    return segs


def collect(batch=10):
    """Read 10 sentences per take with about 1 s between them; the take is split into sentences automatically."""
    d = f"{HOME}/storage/downloads/dataset"
    os.makedirs(f"{d}/clips", exist_ok=True)
    meta = f"{d}/metadata.csv"
    done = sum(1 for _ in open(meta)) if os.path.exists(meta) else 0
    sents = make_sentences() + make_casual()
    print(f"{len(sents)} sentences, {done} recorded so far.")
    i = done
    while i < len(sents):
        group = sents[i:i + batch]
        print("\n" + "\n".join(f"  {i + k + 1:3d}. {t}" for k, t in enumerate(group)))
        cmd = input(f"\nRead the {len(group)} sentences above in order, pausing about 1 s after each.\n"
                    "Enter: start  |  q: quit  > ").strip().lower()
        if cmd == "q":
            break
        if not record():
            continue
        segs = []
        for noise, dur in ((-35, 0.6), (-30, 0.5), (-40, 0.7), (-35, 0.4), (-28, 0.4), (-45, 0.8)):
            segs = _segments(WAV, noise, dur)
            if len(segs) == len(group):
                break
        if len(segs) != len(group):
            print(f"  Found {len(segs)} segments, expected {len(group)}. Read this take again with longer pauses.")
            continue
        for k, ((a, b), text) in enumerate(zip(segs, group)):
            name = f"{i + k:03d}.wav"
            sh("ffmpeg", "-y", "-loglevel", "error", "-i", WAV, "-ss", f"{a:.2f}", "-to", f"{b:.2f}",
               "-ar", "16000", "-ac", "1", f"{d}/clips/{name}")
            with open(meta, "a") as f:
                f.write(f"{name}|{text}\n")
        i += len(group)
        print(f"  Done, {i}/{len(sents)} sentences saved.")
    print(f"Saved {i} sentences to {d}.")


# ---------------------------------------------------------------- HTTP server for the Android app
PORT_APP = int(os.environ.get("PORT_APP", "8765"))


# Measured on 65 held-out personal recordings plus noise and garbage audio: a mean below -0.35 catches 88%
# of misheard sentences and wrongly re-asks only 1% of correctly heard ones.
CONF_MIN_MEAN = -0.35
CHAT_MIN_MEAN = -0.2   # non-command sentences only go to Qwen when recognition is very confident
QUESTION = r"\b(khong|gi|sao|nao|bao gio|o dau|the nao|nhu the nao|ai|nhi|ha|a|chua|bao nhieu|vi sao|tai sao|co nen)\b"


def confidence(text):
    c = state.get("stt_conf")
    if c and c[0] == text.lower().strip():
        return c[1]
    return 0.0          # typed text or no score available: treat as confident


def serve_text(text):
    """Handle one sentence. Returns a dict for the app: the reply, screens to open, and whether to listen again."""
    state["intents"] = []
    state["devices"] = []
    conf = confidence(text)
    if conf < CONF_MIN_MEAN:
        return {"reply": UNSURE, "listen_again": True, "intents": [], "unsure": True}
    pend = state.pop("pending", None)
    if pend:                                   # this is the answer to a follow-up question
        name, args, answers = pend
        answers = answers + [text]
        state["answers"] = list(answers)
        try:
            reply = TOOLS[name](**args)
        except NeedInput as q:
            state["pending"] = (name, args, answers)
            return {"reply": str(q), "listen_again": True, "intents": []}
        except Exception as e:
            reply = f"Không làm được: {e}"
        return {"reply": reply, "listen_again": False, "intents": state["intents"]}
    route = fast_route(text)
    if route is None:
        # No rule matched: only ask Qwen when recognition is very confident and it clearly is a question or chat.
        if conf < CHAT_MIN_MEAN or len(text.split()) < 3 or not re.search(QUESTION, plain(text.lower())):
            return {"reply": UNSURE, "listen_again": True, "intents": [], "unsure": True}
        try:
            plan = route_with_model(text)
        except Exception as e:
            return {"reply": f"Có lỗi rồi: {e}", "listen_again": False, "intents": []}
        name = plan.get("tool", "none")
        route = (name, plan.get("args") or {}) if name in TOOLS else None
        if not route:
            return {"reply": plan.get("reply") or "Ừ.", "listen_again": False, "intents": []}
    name, args = route
    args = args if isinstance(args, dict) else {}
    state["answers"] = []
    try:
        reply = TOOLS[name](**args)
    except NeedInput as q:
        state["pending"] = (name, args, [])
        return {"reply": str(q), "listen_again": True, "intents": []}
    except TypeError:
        reply = "Mình chưa nghe đủ thông tin."
    except Exception as e:
        reply = f"Không làm được: {e}"
    return {"reply": reply, "listen_again": False, "intents": state["intents"]}


def hear_wav(data):
    """The app already sends 16 kHz mono WAV: write it as is and skip ffmpeg (~0.3 s saved on the phone)."""
    import struct
    ok = (len(data) > 44 and data[:4] == b"RIFF" and struct.unpack("<H", data[22:24])[0] == 1
          and struct.unpack("<I", data[24:28])[0] == 16000)
    if ok:
        open(WAV, "wb").write(data)
    else:
        raw = f"{HOME}/.cache/app_in.wav"
        open(raw, "wb").write(data)
        sh("ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-ar", "16000", "-ac", "1", WAV)
    return best_transcribe()


TOKEN_FILE = os.path.join(HOME, ".config", "vivi", "token")
MAX_BODY = 8 * 1024 * 1024   # 8 MB is far more than a 12 s recording


def _check_token(sent):
    """The Vivi app sends a random token. The first one seen is saved (pairing); after that only requests
    with the same token are served, so other apps on the phone cannot use this server.
    Run `python vivi.py --unpair` after reinstalling the app."""
    sent = (sent or "").strip()
    try:
        saved = open(TOKEN_FILE).read().strip()
    except OSError:
        saved = ""
    if saved:
        import hmac
        return bool(sent) and hmac.compare_digest(saved, sent)
    if len(sent) < 32:
        return False
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(sent)
    print("(paired with the Vivi app)", flush=True)
    return True


def serve():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    init_cache()
    if os.path.isdir(ZIP) and os.path.exists(STTD):
        t0 = time.time()
        transcribe_daemon_warm()
        print(f"(Zipformer loaded into RAM: {time.time() - t0:.1f}s)", flush=True)
    if os.path.exists(TTSD) and _tts_heads():
        t0 = time.time()
        if _ensure_ttsd() is not None:
            print(f"(VieNeu TTS loaded into RAM: {time.time() - t0:.1f}s)", flush=True)

    class H(BaseHTTPRequestHandler):
        def _send(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send({"ok": True})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                return self._send({"error": "bad request"}, 400)
            if not _check_token(self.headers.get("X-Vivi-Token")):
                return self._send({"error": "not paired"}, 403)
            data = self.rfile.read(n)
            t0 = time.time()
            if self.path.startswith("/cancel"):
                state.pop("pending", None)
                return self._send({"ok": True})
            if self.path.startswith("/tts_stream"):
                text = (json.loads(data or b"{}").get("text") or "").strip()
                if not text:
                    self.send_response(204)
                    self.end_headers()
                    return
                pcm, sr = _tts_lookup_cache(text)
                if pcm is not None:
                    lead = b"\x00\x00" * (sr * 3 // 100)
                    body = lead + pcm
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("X-Sample-Rate", str(sr))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    print(f"  tts cache 0.00s ({sr}Hz): {text[:50]!r}", flush=True)
                    return
                with _ensure_tts_lock():
                    ready = _ensure_ttsd() is not None
                if not ready:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("X-Sample-Rate", "48000")
                self.end_headers()
                try:
                    self.wfile.write(b"\x00\x00" * 1440)
                    self.wfile.flush()
                    first_t = None
                    for chunk in tts_iter_chunks(text):
                        if first_t is None:
                            first_t = time.time() - t0
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    print(f"  tts stream first={first_t or 0:.2f}s total={time.time() - t0:.2f}s: {text[:50]!r}", flush=True)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if self.path.startswith("/hear") or self.path.startswith("/voice"):
                heard = hear_wav(data)
                if self.path.startswith("/hear"):
                    print(f"  nghe {time.time() - t0:.2f}s: {heard!r}", flush=True)
                    return self._send({"heard": heard})
            else:
                heard = json.loads(data or b"{}").get("text", "")
            t1 = time.time()
            if not heard.strip():
                return self._send({"heard": "", "reply": "", "listen_again": False, "intents": [], "devices": []})
            bat = self.headers.get("X-Battery", "")
            if "," in bat:
                pct, chg = bat.split(",", 1)
                state["battery_from_app"] = {"percentage": int(pct), "status": "CHARGING" if chg == "1" else ""}
            state["end"] = False
            out = serve_text(heard)
            out["heard"] = heard
            out["devices"] = state.get("devices", [])
            out["end"] = bool(state.pop("end", False))
            if out.get("reply"):
                state["last_reply"] = out["reply"]
            print(f"[{time.strftime('%H:%M:%S')}] {heard!r} -> {out['reply']!r} "
                  f"(nghe {t1 - t0:.2f}s, làm {time.time() - t1:.2f}s)", flush=True)
            self._send(out)

        def log_message(self, *a):
            pass

    print(f"Vivi is listening for the app on port {PORT_APP}. Ctrl+C to stop.", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT_APP), H).serve_forever()


def main():
    if MODE == "--stt-test":
        return stt_test()
    if MODE == "--collect":
        return collect()
    if MODE == "--serve":
        return serve()
    if MODE == "--unpair":
        if os.path.exists(TOKEN_FILE):
            os.remove(TOKEN_FILE)
        print("Unpaired. The next Vivi app that connects will be paired.")
        return
    init_cache()
    if MODE == "--once":
        text = listen()
        if text:
            print("You:", text)
            reply = handle(text)
            print("Vivi:", reply)
            speak(reply, wait=True)
        return
    while True:
        try:
            if MODE == "--voice":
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
        print("Vivi:", reply)
        if MODE == "--voice":
            speak(reply)


if __name__ == "__main__":
    main()
