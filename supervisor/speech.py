"""Server voice catalogue and on-demand engine processes. The web service needs only the stdlib."""
from __future__ import annotations

import array
import atexit
import filecmp
import http.client
import json
import math
import os
import queue
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import Future
from datetime import date

from . import core
from .loudness import Leveler

IDLE_S, _ = core.knob("SHAFT_SPEECH_IDLE_S", "1800", core.positive_int,
                      "seconds without use before the web service unloads a speech engine",
                      group="Runs and conversations", services=("web",))
WAIT_S = 10
STALL_S = 20
LOAD_S = 120          # an engine's first audio: loading takes 10 to 15 s, several times that on a busy Mac
POLL_S = 0.1
FRAME = struct.Struct("!cI")  # ready (sample rate), audio, end, or error, then payload size
SILENCE_THRESHOLD = 330       # about -40 dBFS in signed 16-bit PCM
SWITCH_PAUSE_MS = 200
VENV = core.PROJECT / ".venv-speech"
ZONOS = core.PROJECT / ".models" / "zonos3-mini"
WORKER = core.PROJECT / "supervisor" / "speech_worker.py"
POCKET_VOICES = (
    "giovanni", "alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles", "cosette", "daan", "eponine",
    "estelle", "eve", "fantine", "george", "jane", "javert", "jean", "juergen", "lola", "marius", "mary",
    "michael", "paul", "peter_yearsley", "rafael", "stuart_bell", "vera",
)
ZONOS_LANGUAGES = {
    "giovanni": ("it-IT", "it"), "ginevra": ("it-IT", "it"), "lorenzo": ("it-IT", "it"),
    "savannah": ("en-US", "en_us"), "wyatt": ("en-US", "en_us"),
    "imogen": ("en-GB", "en_gb"), "rupert": ("en-GB", "en_gb"),
}
OWN_VOICES = core.PROJECT / "supervisor" / "speech_voices"     # added to ZONOS's own when it starts
# What each tone (tones.TONES) asks of ZONOS, and a plain sentence (None) of an instance that speaks with emotion. Chosen by
# ear among measured doses: in Italian every word is still understood. Its guide's own doses made a man's voice shout.
_LIVELY = "expressive.expressive"
ZONOS_TONES = {
    None: {_LIVELY: 6},
    "happy": {"emotions.happy": 1.5, _LIVELY: 4}, "warm": {"emotions.content": 2, _LIVELY: 4},
    "curious": {"emotions.interested": 1.5, _LIVELY: 4}, "puzzled": {"emotions.confused": 1, _LIVELY: 3},
    "firm": {"mood.dominance": 2, _LIVELY: 4},
    "urgent": {"mood.arousal": 1.5, "delivery.tempo": 0.2, _LIVELY: 2},
    "calm": {"emotions.serene": 3, _LIVELY: 4},
    "sorry": {"emotions.sad": 4, "delivery.tempo": -0.3, _LIVELY: 3},
    "ironic": {"mood.valence": 1.5, "mood.arousal": -1.5, "delivery.conversational": 2, "delivery.tempo": -0.4},
}
ZONOS_STRONG = {       # "[tone: happy strong]"
    "happy": {"emotions.happy": 2.2, _LIVELY: 5}, "warm": {"emotions.content": 3, _LIVELY: 6},
    "curious": {"emotions.interested": 2.2, _LIVELY: 4}, "puzzled": {"emotions.confused": 1.4, _LIVELY: 4},
    "firm": {"mood.dominance": 3, _LIVELY: 6},
    "urgent": {"mood.arousal": 2.2, "delivery.tempo": 0.2, _LIVELY: 4},
    "calm": {"emotions.serene": 4.5, _LIVELY: 5},
    "sorry": {"emotions.sad": 6, "delivery.tempo": -0.3, _LIVELY: 3},
    "ironic": {"mood.valence": 1.5, "mood.arousal": -2, "delivery.conversational": 2.5, "delivery.tempo": -0.6, _LIVELY: -4},
}
ZONOS_LEAN = {"emphasis_nv_nodur.emphasis": 4.8, "mood.arousal": 1.2}     # on the word an instance leans on
TURN_PAUSE_S = 0.22    # before a sentence whose tone differs from the last one's
PAUSES_S = {"short": 0.5, "long": 1.1}     # where an instance asks for one
FEW_WORDS = 3          # before a pause: with "…" after them ZONOS often says nothing at all, with a comma seldom
TRIES = 3              # a stretch it said nothing for, as it does with one word now and then, is asked for again
CATALOGUE = {
    f"server:{engine}:{name}": {
        "identifier": f"server:{engine}:{name}", "name": f"{name.replace('_', ' ').title()} ({label})",
        "language": language, "quality": "premium",
    }
    for engine, label, rows in (
        ("pocket", "Pocket", ((name, "it-IT") for name in POCKET_VOICES)),
        ("zonos", "ZONOS", ((name, locale) for name, (locale, _) in ZONOS_LANGUAGES.items())),
    )
    for name, language in rows
}


class Unavailable(RuntimeError):
    pass


class Refused(ValueError):
    pass


class Disconnected(Exception):
    pass


def _env():
    """The engines are other people's code: they get what a process needs to run, and nothing the service holds."""
    keep = ("HOME", "PATH", "TMPDIR", "LANG", "USER", "HF_HOME", "HF_HUB_CACHE", "XDG_CACHE_HOME")
    return {**{k: os.environ[k] for k in keep if k in os.environ}, "HF_HUB_OFFLINE": "1"}


def state_path():
    return core.SUP_DIR / "speech.json"


def state():
    try:
        data = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def emotional(identifier):
    """Whether a voice can say a sentence in a tone now. An older ZONOS download may lack the file that steers it."""
    return (identifier in CATALOGUE and identifier.split(":")[1] == "zonos" and bool(state().get("zonos"))
            and (ZONOS / "gguf" / "steer.gguf").is_file())


def available():
    enabled = state()
    return [{**row, **({"emotion": True} if emotional(identifier) else {})}
            for identifier, row in CATALOGUE.items() if enabled.get(identifier.split(":")[1])]


# Issue 374: only switch an Italian voice for clear English clauses.
_ITALIAN_FUNCTION_WORDS = set("""
    ciao grazie prego buongiorno buonasera ecco fatto certo scusa allora esatto perfetto
    il lo la gli le un uno una di del dello della dei degli delle da dal dallo dalla dai dagli dalle al allo
    alla ai agli alle nel nello nella nei negli nelle sul sullo sulla sui sugli sulle con su per e o ma che
    chi cui non ho hai ha abbiamo avete hanno sono sei siamo siete era erano è mi ti ci vi si ne lui lei loro
    questo questa questi queste quello quella quelli quelle anche ancora già poi più qualche ogni tutto tutta
    tutti tutte se perché quindi mentre dopo prima senza fra tra verso fino quale quali quando dove qui cosa
    dunque mio mia miei mie tuo tua tuoi tue suo sua suoi sue nostro nostra nostri nostre come ed ad od sotto
    sopra oppure io tu noi voi vostro nessun nessuna oggi ieri domani subito spesso sempre mai ora adesso
    molto bene
""".split())
_ENGLISH_FUNCTION_WORDS = set("""
    the of and to is was were you your we our they their this that with for from have has had will would can
    could should not it's please what when how why who there been by at if but my don't let's thanks thank
    hasn't haven't won't can't couldn't didn't does doesn't these those them he she his her its into about
    after before where which did must shall also
""".split())
_CLAUSE_PUNCTUATION = re.compile(r'[.,;:!?—–()"“”«»]+')
_ABBREVIATIONS = set("""
    e.g i.e etc vs dr mr mrs ms prof jr sr approx ca cf st no
    ecc es p.es sig sigg sig.ra sig.na dott dott.ssa proff ing avv cfr pag pagg fig tel
""".split())
_DOTTED_ABBREVIATIONS = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in sorted(_ABBREVIATIONS) if "." in word)
                                   + r")\b", re.IGNORECASE)
_WORDS = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")


def _clause_language(part):
    """"it", "en", or None for a clause that shows neither ("then call me", "pull request")."""
    part = unicodedata.normalize("NFC", part)
    words = [word.lower().replace("’", "'") for word in _WORDS.findall(_DOTTED_ABBREVIATIONS.sub(" ", part))]
    if re.search(r"[àèéìòóù]", part, re.IGNORECASE) or any(
        word in _ITALIAN_FUNCTION_WORDS or (
            "'" in word and word.split("'")[0] in {"l", "d", "dell", "all", "nell", "dall", "sull", "un", "c"}
        )
        for word in words
    ):
        return "it"
    quoted = re.fullmatch(r'\s*[(]*["“].*["”][).,;:!?]*\s*', part, re.DOTALL)
    if len(words) >= 3 and sum(word in _ENGLISH_FUNCTION_WORDS for word in words) >= (1 if quoted else 2):
        return "en"
    return None


def segments(text: str) -> list[tuple[str, str]]:
    """Split at clause punctuation, retaining every character and merging like languages."""
    parts = []
    start = 0
    for match in _CLAUSE_PUNCTUATION.finditer(text):
        left, right = match.span()
        before = left == 0 or text[left - 1].isspace()
        after = right == len(text) or text[right].isspace()
        if not (before or after):
            continue
        if match[0] == ".":
            word = re.search(r"\b[^\W\d_]+(?:\.[^\W\d_]+)*$", text[:left])
            if word and word[0].lower() in _ABBREVIATIONS:
                continue
        # A spaced dash can also be part of a date or time range.
        if match[0] in ("—", "–") and text[:left].rstrip()[-1:].isdigit() and text[right:].lstrip()[:1].isdigit():
            continue
        end = left if before and match[0][0] in '("“«' else right
        if end > start:
            parts.append(text[start:end])
            start = end
    if start < len(text):
        parts.append(text[start:])

    languages = [_clause_language(part) for part in parts]
    other = "en" if "en" in languages and "it" not in languages else "it"     # what a clause of neither follows
    result = []
    leading = ""
    for part, lang in zip(parts, languages):
        if not any(char.isalnum() for char in part):
            if result:
                lang, previous = result[-1]
                result[-1] = lang, previous + part
            else:
                leading += part
            continue
        lang = lang or other
        if result and result[-1][0] == lang:
            result[-1] = lang, result[-1][1] + part
        else:
            result.append((lang, leading + part))
        leading = ""
    return result or [("it", text)]


# English words an Italian voice gets wrong, in the spelling it says better, found by having speech recognition write
# down what each voice said (213 common words; Pocket's choices were tried again in two new sentences). The words that
# are not here were understood as written, or no spelling helped ("call", "coach").
ENGLISH_WORDS = {
    "pocket": {
        "batch": "bètch", "cache": "cash", "check-in": "cèk in", "check-out": "cek àut", "checkout": "cek àut",
        "checklist": "cek list", "crash": "crèsh", "deal": "diil", "highlight": "ailàit", "homepage": "home page",
        "policy": "pòlisi", "queue": "chiù", "thread": "thred", "throughput": "truput", "timeline": "tàimlain",
        "voice": "vòis", "voucher": "vàucer", "whitelist": "uàit list", "wrapper": "ràpper",
    },
    "zonos": {"font": "fònt", "queue": "chiù", "whitelist": "uàit list"},
}
# Protect URL, mail, path and filename tokens before considering individual words.
_PROTECTED_TOKEN = re.compile(
    r"(?:[\w+.-]+://|www\.)[^\s<>\"“”«»]+"
    r"|[\w.!#$%&'*+/=?^_`{|}~-]+@[\w.-]+"
    r"|[\w-]+(?:\.[\w-]+)+(?:[:/?#][^\s<>\"“”«»]+)?"
    r"|[\w.+@/~\\-]*[/\\@][\w.+@/~\\-]*"
    r"|(?<!\w)\.[\w-]+",
    re.IGNORECASE,
)


def respell(text, engine):
    words = ENGLISH_WORDS[engine]
    if not words:
        return text
    entries = sorted(words, key=len, reverse=True)
    alternatives = [r"[-\s]+".join(re.escape(word) for word in re.split(r"[-\s]+", entry)) for entry in entries]
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)", re.IGNORECASE)
    replacements = {re.sub(r"[-\s]+", " ", word): value for word, value in words.items()}
    return "".join(
        part if i % 2 else pattern.sub(lambda m: replacements[re.sub(r"[-\s]+", " ", m[0].lower())], part)
        for i, part in enumerate(re.split(f"({_PROTECTED_TOKEN.pattern})", text, flags=re.IGNORECASE))
    )


_UNITS = ("zero", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove",
          "dieci", "undici", "dodici", "tredici", "quattordici", "quindici", "sedici",
          "diciassette", "diciotto", "diciannove")
_TENS = ("", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta", "novanta")
_MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
           "settembre", "ottobre", "novembre", "dicembre")
_WEEKDAYS = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
_MONTH_ABBR = dict(zip(("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"), _MONTHS))
_WEEKDAY_ABBR = {day[:3]: day for day in _WEEKDAYS}

# A number must stand on its own. A final full stop or comma can be punctuation.
_NUMBER_START = r"(?<![\w/:.@#=+?&%–—-])"
_NUMBER_END = r"(?![\w/:@#=&%]|[.,–—-][0-9])"
_DASH = r"[ \t]*[-–—][ \t]*"
_CLOCK = r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?"
_HOUR_PREFIX = r"(?:(?:(?:(?:alle|dalle)[ \t]+)?ore|alle|dalle|le|(?:tra|fra)[ \t]+le)[ \t]+|(?:all|dall)['’][ \t]*)"
_DATE = r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}/[0-9]{1,2}(?:/[0-9]{4}|/[0-9]{2})?)"
_WEEKDAY = "|".join(_WEEKDAYS)
_FRACTIONS = {"1/2", "1/3", "2/3", "1/4", "3/4"}
_PARTITIVE = r"[ \t]+(?:di\b|d['’]|dell['’]|della\b|dello\b|dei\b|degli\b|delle\b|del\b(?![ \t]+[0-9]{4}\b))"
_DATE_PREFIX = rf"(?:il|dal|al|del|{_WEEKDAY})[ \t]+"


def _italian_number(n):
    if n < 20:
        return _UNITS[n]
    if n < 100:
        tens, unit = divmod(n, 10)
        head = _TENS[tens][:-1] if unit in (1, 8) else _TENS[tens]
        return head + ("tré" if unit == 3 else _UNITS[unit] if unit else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        head = ("" if hundreds == 1 else _UNITS[hundreds]) + "cento"
        if rest // 10 == 8 or rest == 8:
            head = head[:-1]
    else:
        thousands, rest = divmod(n, 1000)
        head = "mille" if thousands == 1 else _UNITS[thousands] + "mila"
    return head + ("tré" if rest == 3 else _italian_number(rest) if rest else "")


def _clock_words(value, prefix):
    h, m, *seconds = map(int, re.split("[:.]", value))
    if h > 23 or m > 59 or (seconds and seconds[0] > 59):
        raise ValueError("invalid time")
    words = "mezzanotte" if h == 0 else "una" if h == 1 else _italian_number(h)
    lower = prefix.strip().lower()
    if lower in ("alle", "dalle", "all'", "dall'", "all’", "dall’"):
        start = "d" if lower.startswith("d") else ""
        preposition = "a " if h == 0 else "all'" if h == 1 else "alle "
        prefix = start + preposition
    if lower == "le":
        prefix = "" if h == 0 else "l'" if h == 1 else prefix
    elif lower in ("tra le", "fra le") and h in (0, 1):
        prefix = lower.split()[0] + (" " if h == 0 else " l'")
    if seconds and seconds[0]:
        sec = seconds[0]
        if m:
            words += ", " + ("un minuto" if m == 1 else _italian_number(m) + " minuti")
        words += " e " + ("un secondo" if sec == 1 else _italian_number(sec) + " secondi")
    elif m:
        words += " e " + _italian_number(m)
    return prefix + words


def _expand_times(text):
    pattern = (rf"{_NUMBER_START}(?P<prefix>{_HOUR_PREFIX})?"
               rf"(?P<first>{_CLOCK}|[0-9]{{1,2}}\.[0-9]{{2}})"
               rf"(?:{_DASH}(?P<last>{_CLOCK}|[0-9]{{1,2}}\.[0-9]{{2}}))?{_NUMBER_END}")

    def expand(match):
        first, last, prefix = match["first"], match["last"], match["prefix"] or ""
        if not prefix and ("." in first or (last and "." in last)):
            return match[0]
        try:
            if last:
                return _clock_words(first, "dalle ") + " " + _clock_words(last, "alle ")
            return _clock_words(first, prefix)
        except ValueError:
            return match[0]

    return re.sub(pattern, expand, text, flags=re.IGNORECASE)


def _date_words(value):
    if "-" in value:
        year, month, day = map(int, value.split("-"))
    else:
        day, month, *years = map(int, value.split("/"))
        year = years[0] if years else None
        if years and len(value.rsplit("/", 1)[1]) == 2:
            year += 2000
    date(year if year is not None else 2000, month, day)
    words = ("primo" if day == 1 else _italian_number(day)) + " " + _MONTHS[month - 1]
    return words if year is None else words + " " + _italian_number(year)


def _expand_dates(text):
    months = "|".join((*_MONTHS, *_MONTH_ABBR))
    weekdays = "|".join(_WEEKDAY_ABBR)
    text = re.sub(rf"\b({weekdays})\.?([ \t]+)(?=[0-9]{{1,2}}(?:/|°?[ \t]+(?:{months})\b)|[0-9]{{4}}-)",
                  lambda m: _WEEKDAY_ABBR[m[1].lower()] + m[2], text, flags=re.IGNORECASE)

    def month(match):
        prefix, day, abbreviation, dot = match.groups()
        following = text[match.end():]
        year = re.match(r"[ \t]+[0-9]{4}\b", following)
        end = re.match(r'[ \t]*(?:$|[.,;:!?\])"”])', following)
        if dot and following.lstrip()[:1].isupper():
            end = True
        clock = re.match(rf"[ \t]+(?:{_HOUR_PREFIX})?{_CLOCK}{_NUMBER_END}", following, re.IGNORECASE)
        if abbreviation.lower() == "set" and re.match(r"[ \t]+di\b", following, re.IGNORECASE):
            return match[0]
        if prefix or year or (abbreviation.lower() != "set" and (end or clock)):
            return (prefix or "") + day + _MONTH_ABBR[abbreviation.lower()] + (dot if end else "")
        return match[0]

    text = re.sub(rf"{_NUMBER_START}({_DATE_PREFIX})?((?:0?[1-9]|[12][0-9]|3[01])°?[ \t]+)"
                  rf"({'|'.join(_MONTH_ABBR)})\b(\.?)", month, text, flags=re.IGNORECASE)

    nearby_clock = rf"(?:(?:{_HOUR_PREFIX})?{_CLOCK}|{_HOUR_PREFIX}[0-9]{{1,2}}\.[0-9]{{2}})"

    def expand(match):
        prefix, first, last = match["prefix"] or "", match["first"], match["last"]
        short = first.count("/") == 1 and (not last or last.count("/") == 1)
        if short and re.match(_PARTITIVE, text[match.end():], re.IGNORECASE):
            return match[0]
        if short and not prefix:
            if first in _FRACTIONS or last in _FRACTIONS:
                return match[0]
            after = re.match(rf"[ \t]+{nearby_clock}{_NUMBER_END}", text[match.end():], re.IGNORECASE)
            before = re.search(rf"{_NUMBER_START}{nearby_clock}[ \t]+$", text[:match.start()], re.IGNORECASE)
            if not (after or before):
                return match[0]
        try:
            words = _date_words(first)
            if last:
                weekday = prefix if prefix.strip().lower() in _WEEKDAYS else ""
                return weekday + "dal " + words + " al " + _date_words(last)
            return prefix + words
        except ValueError:
            return match[0]

    return re.sub(rf"{_NUMBER_START}(?P<prefix>{_DATE_PREFIX})?(?P<first>{_DATE})"
                  rf"(?:{_DASH}(?P<last>{_DATE}))?{_NUMBER_END}", expand, text, flags=re.IGNORECASE)


_FRACTIONS = {"1/2": "mezzo", "1/3": "terzo", "2/3": "due terzi", "1/4": "quarto", "3/4": "tre quarti"}


def prepare(text):
    """Expand the few Italian forms the normalizer cannot infer from context."""
    capital = text[:1].isupper()

    def version(match):
        digits = match[0]
        if digits[0] in "vV":
            digits = "versione " + digits[1:]
        return digits.replace(".", " punto ")

    def duration(match):
        hours, minutes = match.groups()
        return f"{hours} {'ora' if hours == '1' else 'ore'} e {minutes} {'minuto' if minutes == '1' else 'minuti'}"

    text = re.sub(r"(?<![\w.])(?:[vV][0-9]+(?:\.[0-9]+)+|[0-9]+(?:\.[0-9]+){2,})(?!\w|\.[0-9])",
                  version, text)
    text = re.sub(r"#([0-9]+)\b", r"numero \1", text)
    # Leave dates and times inside URLs as they were.
    parts = re.split(r"((?:https?://|ftp://|www\.)\S+)", text, flags=re.IGNORECASE)
    text = "".join(part if i % 2 else _expand_times(_expand_dates(part)) for i, part in enumerate(parts))
    # What is still a fraction after an article is no date, but the normaliser would make it one.
    text = re.sub(r"\b(il|al|dal|del) ([12]/[23]|[13]/4)(?=[ \t]+d(?:i|el|ell[oae]|ei|egli|elle)\b|[ \t]+d(?:ell)?['’])",
                  lambda m: f"{m[1]} {_FRACTIONS.get(m[2], m[2])}", text, flags=re.IGNORECASE)
    text = re.sub(r"\b([0-9]+)h(?=[0-9]|[ \t]+[0-9]+m\b)[ \t]*([0-9]+)m?\b", duration, text)
    # ZONOS garbled the first word when it lost its capital ("Gio 24/12" as "giovedì").
    return text[:1].upper() + text[1:] if capital else text


class Manager:
    def __init__(self, engine):
        self.engine = engine
        self.slot = threading.Lock()
        self.lock = threading.Lock()
        self.proc = None
        self.idle_since = None
        self.marker = None
        self.loaded = False          # the running process has given audio

    def stop(self):
        with self.lock:
            self._stop()

    def _stop(self):
        if self.proc is not None:
            proc, self.proc = self.proc, None
            proc.kill()
            proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    pipe.close()

    def _watch(self, proc):
        while True:
            time.sleep(POLL_S)
            with self.lock:
                if self.proc is not proc:
                    return
                idle = self.idle_since is not None
                if state().get(self.engine) != self.marker or (
                    idle and (proc.poll() is not None or time.monotonic() - self.idle_since >= IDLE_S)
                ):
                    self._stop()
                    return

    def _start(self, marker):
        with self.lock:
            self.idle_since = None
            if self.proc is not None and (self.marker != marker or self.proc.poll() is not None):
                self._stop()
            if self.proc is None:
                self.loaded = False
                self.proc = self.launch()
                self.marker = marker
                threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()
            return self.proc

    def stream(self, name, text, marker, gone, said=None):
        """Yield the sample rate once a first PCM chunk exists, then yield PCM until EOF."""
        arrived = time.monotonic()
        while not gone():
            # Behind a warm-up that still loads the model, what is waited for is the load.
            remaining = arrived + (WAIT_S if self.loaded else LOAD_S) - time.monotonic()
            if remaining <= 0:
                raise Unavailable("The speech engine is busy.")
            if self.slot.acquire(timeout=min(POLL_S, remaining)):
                break
        else:
            raise Disconnected

        proc = audio = None
        started = False
        deadline = time.monotonic() + STALL_S

        def check():
            if gone():
                raise Disconnected
            if state().get(self.engine) != marker:
                raise Unavailable("The speech engine was turned off.")
            if time.monotonic() >= deadline:
                raise Unavailable("The speech engine timed out waiting for audio.")

        try:
            check()
            proc = self._start(marker)
            if not self.loaded:
                deadline = time.monotonic() + LOAD_S
            # Backends use this check while waiting for input, including before the first chunk.
            audio = self.audio(proc, name, text, check, said)
            for rate, pcm in audio:
                deadline = time.monotonic() + STALL_S
                if not started:
                    started = self.loaded = True
                    yield rate
                yield pcm
            if not started:
                raise Unavailable("The speech engine returned no audio.")
        except (Disconnected, GeneratorExit):
            if audio is not None:
                audio.close()            # its reader lets go first: cancel waits for that
            if proc is not None and not self.cancel(proc):
                self.stop()
            if not started:
                raise
        except (Unavailable, OSError, ValueError, http.client.HTTPException) as exc:
            if proc is not None:
                self.stop()
            # Exception payloads from engines can contain the text. Only use our own messages.
            reason = str(exc) if isinstance(exc, Unavailable) else "The speech engine process failed."
            core.log(f"speech {self.engine} ({len(text)} characters): {reason}")
            raise Unavailable(reason) from None
        finally:
            with self.lock:
                self.idle_since = time.monotonic()
            self.slot.release()

    def cancel(self, proc):
        return False


class Pocket(Manager):
    """It has no control over tone: every sentence is neutral."""

    def launch(self):
        self.rate = None
        self.sending = self.can_cancel = False
        self.pending = bytearray()
        proc = subprocess.Popen([str(VENV / "bin" / "python"), "-m", "supervisor.speech_worker"],
                                cwd=core.PROJECT, env=_env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        os.set_blocking(proc.stdin.fileno(), False)
        return proc

    @staticmethod
    def _send(proc, data, check):
        pending = memoryview(json.dumps(data).encode() + b"\n")
        while pending:
            check()
            if select.select([], [proc.stdin], [], POLL_S)[1]:
                try:
                    pending = pending[os.write(proc.stdin.fileno(), pending):]
                except BlockingIOError:
                    pass

    def _frame(self, proc, check):
        # A disconnect can arrive halfway through a frame. Keep the bytes so cancel can drain that frame.
        def fill(size):
            while len(self.pending) < size:
                check()
                if select.select([proc.stdout], [], [], POLL_S)[0]:
                    chunk = proc.stdout.read(size - len(self.pending))
                    if not chunk:
                        raise Unavailable("The Pocket worker exited.")
                    self.pending.extend(chunk)

        fill(FRAME.size)
        kind, size = FRAME.unpack(self.pending)
        if size > 1_000_000:
            raise Unavailable("The Pocket worker sent an invalid frame.")
        fill(FRAME.size + size)
        data = bytes(self.pending[FRAME.size:])
        self.pending.clear()
        return kind, data

    def audio(self, proc, name, text, check, said=None):
        self.sending = self.can_cancel = False
        if self.rate is None:
            kind, data = self._frame(proc, check)
            if kind != b"R" or len(data) != 4 or int.from_bytes(data, "big") == 0:
                raise Unavailable("The Pocket worker could not load its model.")
            self.rate = int.from_bytes(data, "big")
        self.sending = True
        self._send(proc, {"voice": name, "text": text}, check)
        self.can_cancel = True
        while True:
            kind, data = self._frame(proc, check)
            if kind == b"E":
                return
            if kind != b"A" or not data or len(data) % 2:
                raise Unavailable("The Pocket worker could not generate audio.")
            yield self.rate, data

    def cancel(self, proc):
        if not self.sending:       # the client left while the model loads: it goes on loading for the next one
            return proc.poll() is None
        if not self.can_cancel:
            return False
        deadline = time.monotonic() + 1

        def check():
            if time.monotonic() >= deadline:
                raise Unavailable("The Pocket worker did not cancel.")

        try:
            self._send(proc, {"cancel": True}, check)
            while True:
                kind, _ = self._frame(proc, check)
                if kind != b"A":
                    return kind == b"E"
        except (Unavailable, OSError, ValueError):
            return False


def pcm16(raw):
    """Convert complete little-endian float32 samples to little-endian signed PCM."""
    floats = array.array("f")
    floats.frombytes(raw)
    if sys.byteorder != "little":
        floats.byteswap()
    pcm = array.array("h", (int(max(-1, min(1, x)) * 32767) if math.isfinite(x) else 0 for x in floats))
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


class SegmentPause:
    """Keep a short tail at a language switch, or trim both sides of an explicit pause."""

    def __init__(self, rate, first, last):
        self.first = first
        self.last = last
        self.started = first and last
        self.limit = rate * SWITCH_PAUSE_MS // 1000 * 2
        self.pending = []
        self.partial = b""
        self.onset = b""
        self.onset_limit = 0
        self.voiced = False

    def marked(self, rate, before, after, sentence_pause=False):
        if sentence_pause:
            self.started = False
        if before or after and self.first:      # no silence before the first words either: they come sooner
            self.first = False
            self.onset_limit = rate * 30 // 1000 * 2
        if after:
            self.limit = 0

    def feed(self, pcm):
        pcm = self.partial + pcm
        end = len(pcm) - len(pcm) % 2
        self.partial, pcm = pcm[end:], pcm[:end]
        if not pcm:
            return
        if self.started and self.last and self.voiced:
            yield pcm
            return

        samples = array.array("h", pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        end = next((len(samples) - i for i, x in enumerate(reversed(samples))
                    if abs(x) >= SILENCE_THRESHOLD), 0) * 2
        self.voiced = self.voiced or end > 0
        if self.started and self.last:
            yield pcm
            return
        if not end:
            if self.started or self.first:
                self.pending.append(pcm)
            elif self.onset_limit:
                self.onset = (self.onset + pcm)[-self.onset_limit:]
            return
        start = 0
        if not self.started and not self.first:
            start = next(i for i, x in enumerate(samples) if abs(x) >= SILENCE_THRESHOLD) * 2
            if self.onset_limit:
                onset = (self.onset + pcm[:start])[-self.onset_limit:]
                if onset:
                    yield onset
                self.onset = b""
        self.started = True
        # A quiet run followed by speech belongs to the segment, including the first segment's lead.
        yield from self.pending
        self.pending.clear()
        if self.last:
            yield pcm[start:]
        else:
            yield pcm[start:end]
            if end < len(pcm):
                self.pending.append(pcm[end:])

    def finish(self):
        if self.partial:
            raise ValueError("Incomplete PCM sample.")
        if self.started and not self.last:
            remaining = self.limit
            for pcm in self.pending:
                if not remaining:
                    break
                yield pcm[:remaining]
                remaining -= min(remaining, len(pcm))


def speaker_ids(rows):
    matches = {}
    for row in rows:
        names = (row.get("original_name") or "", row.get("label") or "")
        for name in ZONOS_LANGUAGES:
            if any(name == re.split(r"[\s_.-]", value.lower(), maxsplit=1)[0] for value in names):
                # The default ZONOS speaker mode uses the audio row's reference-code sidecar.
                if row.get("source_type") == "audio" or name not in matches:
                    matches[name] = row["id"]
    return matches


def _word_places(text: str) -> dict[tuple[str, int], tuple[int, int]]:
    places, seen = {}, {}
    for m in re.finditer(r"[^\W_]+", text):
        word = m[0].lower()
        count = seen.get(word, 0)
        places[word, count] = m.span()
        seen[word] = count + 1
    return places


def lean_at(said, text: str) -> tuple[int, int] | None:
    """Where in the sentence is the word leant on (tones.Said.lean)."""
    return _word_places(text).get(said.lean) if said and said.lean else None


def pauses_at(said, text: str) -> dict[int, str]:
    """Where to cut the sentence, after the word and any punctuation attached to it."""
    cuts = {}
    if said and said.pauses:
        places = _word_places(text)
        for word, before, kind in said.pauses:
            if span := places.get((word, before)):
                end = span[1]
                while end < len(text) and not (text[end].isspace() or text[end].isalnum()):
                    end += 1
                cuts[end] = kind
    return cuts


def _stretches(parts, cuts):
    """Keep the original offsets, folding a pause at a language boundary into that boundary."""
    pending = iter(sorted(cuts.items()))
    cut = next(pending, None)
    at = 0
    for i, (lang, part) in enumerate(parts):
        stop = at + len(part)
        last_word_end = next((stop - j for j, char in enumerate(reversed(part)) if char.isalnum()), at)
        ends = {}
        while cut and cut[0] <= stop:
            end, kind = cut
            cut = next(pending, None)
            if end > at:
                end = stop if end >= last_word_end else end
                if (end < stop or i < len(parts) - 1) and ends.get(end) != "long":
                    ends[end] = kind
        start = at
        for end, kind in ends.items():
            stretch = part[start - at:end - at]
            if any(char.isalnum() for char in stretch):
                yield lang, stretch, kind
                start = end
        if start < stop:
            yield lang, part[start - at:], None
        at = stop


def steering(said, part: str, lean: tuple[int, int] | None = None, rewrite=lambda text: text) -> dict:
    """What a request to ZONOS adds for how a sentence is said (tones.Said; None: without emotion). `lean`: where in `part`
    is the word leant on, before `rewrite` writes the part out for the voice."""
    if said is None:
        return {}
    out = {"controls": (ZONOS_STRONG if said.strong else ZONOS_TONES)[said.tone]}
    if lean:
        # What comes before it, or after it, is written out alone as in the whole: a date next to it may not be.
        whole, (start, end) = rewrite(part), lean
        before, to = rewrite(part[:start]), rewrite(part[:end])
        since, after = rewrite(part[start:]), rewrite(part[end:])
        if to.startswith(before) and whole.startswith(to):
            start, end = len(before), len(to)
        elif since.endswith(after) and whole.endswith(since):
            start, end = len(whole) - len(since), len(whole) - len(after)
        else:
            return out
        if start < end:
            out |= {"control_spans": [{"start": start, "end": end, "controls": ZONOS_LEAN}],
                    "control_span_lead": 0, "control_span_lag": 0}
    return out


class Zonos(Manager):
    def launch(self):
        self.ready = Future()
        self._add_voices()
        proc = subprocess.Popen(
            [str(ZONOS / ".venv" / "bin" / "python"), str(WORKER), "--zonos",
             str(ZONOS / "gguf" / "backbone-ptq.gguf"), "--host", "127.0.0.1", "--port", "0",
             "--tts-default-voices-dir", str(ZONOS / "gguf" / "voices")],
            cwd=ZONOS, env=_env(),
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        threading.Thread(target=self._read_port, args=(proc, self.ready), daemon=True).start()
        return proc

    @staticmethod
    def _add_voices():
        for source in OWN_VOICES.glob("*/*"):
            target = ZONOS / "gguf" / "voices" / source.relative_to(OWN_VOICES)
            if target.parent.parent.is_dir() and not (
                    target.is_file() and filecmp.cmp(source, target, shallow=False)):
                target.parent.mkdir(exist_ok=True)
                part = target.with_name(f".{target.name}.{os.getpid()}")     # whole at once: another server may be reading
                shutil.copyfile(source, part)
                part.replace(target)

    @staticmethod
    def _read_port(proc, ready):
        # Uvicorn reports the kernel-assigned port after its bind. Keep draining stderr without logging it.
        with proc.stderr:
            for line in proc.stderr:
                if not ready.done() and (match := re.search(rb"Uvicorn running on http://127\.0\.0\.1:(\d+)", line)):
                    ready.set_result(int(match[1]))
        if not ready.done():
            ready.set_result(None)

    def _connect(self, port):
        return http.client.HTTPConnection("127.0.0.1", port, timeout=STALL_S)

    def _generate(self, proc, ready, name, text, emit, done, said=None):
        port = ready.result(timeout=LOAD_S)
        if port is None or proc.poll() is not None or done.is_set():
            raise Unavailable("The ZONOS server exited before it was ready.")
        if port in {*core.LLM_PORTS, core.EMBED_PORT}:
            raise Unavailable("The ZONOS server received a port reserved for a model service.")
        conn = self._connect(port)
        try:
            conn.request("GET", "/v2/speakers")
            with conn.getresponse() as response:
                if response.status != 200:
                    raise Unavailable("The ZONOS speaker catalogue could not be loaded.")
                speakers = speaker_ids(json.load(response)["speakers"])
        finally:
            conn.close()

        if name not in speakers:
            raise Unavailable("The ZONOS speaker is missing from its catalogue.")
        language = ZONOS_LANGUAGES[name][1]
        parts = segments(text) if language == "it" else [(language, text)]
        stretches = list(_stretches(parts, pauses_at(said, text)))
        previous_rate = None
        lead = max(TURN_PAUSE_S if said and said.turn else 0, PAUSES_S.get(said.before, 0) if said else 0)
        after_pause = False
        lean, at = lean_at(said, text), 0

        def send(pcm):
            nonlocal lead, heard
            if lead:        # with the voice, so that a pause alone never passes for audio
                emit((rate, bytes(2 * round(rate * lead))))
                lead = 0
            if not done.is_set():
                emit((rate, pcm))
                heard = True

        for i, (lang, part, kind) in enumerate(stretches):
            here = lean and at <= lean[0] < at + len(part) and (lean[0] - at, lean[1] - at)
            at += len(part)
            if done.is_set():
                return
            if language == "it":
                if not any(char.isalnum() for char in part):
                    continue
                if lang != "it":
                    lang = "en_us"
            rewrite = (lambda text: respell(prepare(text), "zonos")) if lang == "it" else (lambda text: text)
            spoken = rewrite(part)
            if kind and part.rstrip().rstrip("\"'”’)]}»").rstrip()[-1:].isalnum():
                spoken = spoken.rstrip() + ("," if len(re.findall(r"[^\W_]+", part)) <= FEW_WORDS else "…")
            body = json.dumps({"text": spoken, "stream": True, "format": "pcm", "language": lang,
                               "speaker_embedding_id": speakers[name],
                               **steering(said, part, here, rewrite)})
            heard = False
            for _ in range(TRIES):
                conn = self._connect(port)
                try:
                    conn.request("POST", "/v2/generate", body, {"Content-Type": "application/json"})
                    with conn.getresponse() as response:
                        if response.status != 200:
                            raise Unavailable(f"The ZONOS server refused generation (HTTP {response.status}).")
                        rate = int(response.headers.get("X-Sample-Rate", "44100"))
                        if rate <= 0 or (previous_rate is not None and rate != previous_rate):
                            raise Unavailable("The ZONOS server returned an invalid sample rate.")
                        previous_rate = rate
                        level = Leveler(rate, after_pause or bool(said and said.later))
                        pause = SegmentPause(rate, i == 0, i == len(stretches) - 1)
                        pause.marked(rate, after_pause, kind, bool(lead and said.before))
                        tail = b""
                        while raw := response.read1(65536):
                            if done.is_set():   # closing the connection stops this generation
                                return
                            raw = tail + raw
                            end = len(raw) - len(raw) % 4
                            if end:
                                for pcm in pause.feed(pcm16(level.feed(raw[:end]))):
                                    if done.is_set():
                                        return
                                    send(pcm)
                            tail = raw[end:]
                        if tail or proc.poll() is not None:
                            raise Unavailable("The ZONOS audio stream ended unexpectedly.")
                        if not done.is_set():
                            for pcm in (*pause.feed(pcm16(level.finish())), *pause.finish()):
                                if done.is_set():
                                    return
                                send(pcm)
                finally:
                    conn.close()
                if pause.voiced or done.is_set():
                    break
            if kind and heard and not done.is_set():
                emit((rate, bytes(2 * round(rate * PAUSES_S[kind]))))
            after_pause = kind is not None

    def audio(self, proc, name, text, check, said=None):
        # HTTP reads block. Keep them on a separate thread so the request can notice a disconnect or a stall
        # even before the response headers. Killing the child closes its connection and stops generation.
        chunks = queue.Queue(maxsize=2)
        done = threading.Event()
        ready = self.ready

        def emit(chunk):
            while not done.is_set():
                try:
                    chunks.put(chunk, timeout=POLL_S)
                    return
                except queue.Full:
                    pass

        def read():
            try:
                self._generate(proc, ready, name, text, emit, done, said)
                emit(None)
            except Unavailable as exc:
                emit(exc)
            except Exception:
                emit(Unavailable("The ZONOS server connection failed."))

        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        try:
            while True:
                check()
                try:
                    chunk = chunks.get(timeout=POLL_S)
                except queue.Empty:
                    continue
                if chunk is None:
                    return
                if isinstance(chunk, Unavailable):
                    raise chunk
                yield chunk
        finally:
            done.set()

    def cancel(self, proc):
        """A server that loads in ten seconds outlives the sentences it is interrupted in."""
        if not self.loaded:
            return proc.poll() is None       # it goes on loading for the next one
        self.reader.join(2)
        return not self.reader.is_alive()


MANAGERS = {"pocket": Pocket("pocket"), "zonos": Zonos("zonos")}


def stop_all():
    for manager in MANAGERS.values():
        manager.stop()


atexit.register(stop_all)


def stream(identifier, text, gone=lambda: False, said=None):
    """`said`: how to say it (tones.Said), None for without emotion. Left out for a voice that has none."""
    if identifier not in CATALOGUE:
        raise Refused("Unknown server voice.")
    _, engine, name = identifier.split(":")
    marker = state().get(engine)
    if not marker:
        raise Refused("This speech engine is not set up on the server Mac.")
    return MANAGERS[engine].stream(name, text, marker, gone, said if emotional(identifier) else None)


def warm(identifier):
    if identifier not in CATALOGUE or not state().get(identifier.split(":")[1]):
        return

    def run():
        try:
            for _ in stream(identifier, "Ciao." if CATALOGUE[identifier]["language"] == "it-IT" else "Hi."):
                pass
        except (Refused, Unavailable):
            pass

    threading.Thread(target=run, daemon=True).start()
