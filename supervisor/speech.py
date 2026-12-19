"""Server voice catalogue and on-demand engine processes. The web service needs only the stdlib."""
from __future__ import annotations

import array
import atexit
import http.client
import json
import math
import os
import queue
import re
import select
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from datetime import date

from . import core

IDLE_S, _ = core.knob("SHAFT_SPEECH_IDLE_S", "1800", core.positive_int,
                      "seconds without use before the web service unloads a speech engine",
                      group="Runs and conversations", services=("web",))
WAIT_S = 10
STALL_S = 20
LOAD_S = 120          # an engine's first audio: loading takes 10 to 15 s, several times that on a busy Mac
POLL_S = 0.1
FRAME = struct.Struct("!cI")  # ready (sample rate), audio, end, or error, then payload size
VENV = core.PROJECT / ".venv-speech"
ZONOS = core.PROJECT / ".models" / "zonos3-mini"
WORKER = core.PROJECT / "supervisor" / "speech_worker.py"
POCKET_VOICES = (
    "giovanni", "alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles", "cosette", "daan", "eponine",
    "estelle", "eve", "fantine", "george", "jane", "javert", "jean", "juergen", "lola", "marius", "mary",
    "michael", "paul", "peter_yearsley", "rafael", "stuart_bell", "vera",
)
ZONOS_LANGUAGES = {
    "ginevra": ("it-IT", "it"), "lorenzo": ("it-IT", "it"),
    "savannah": ("en-US", "en_us"), "wyatt": ("en-US", "en_us"),
    "imogen": ("en-GB", "en_gb"), "rupert": ("en-GB", "en_gb"),
}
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


def available():
    enabled = state()
    return [dict(row) for identifier, row in CATALOGUE.items() if enabled.get(identifier.split(":")[1])]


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
_HOUR_PREFIX = r"(?:(?:(?:(?:alle|dalle)[ \t]+)?ore|alle|dalle|tra[ \t]+le)[ \t]+|(?:all|dall)['’][ \t]*)"
_DATE = r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}/[0-9]{1,2}(?:/[0-9]{4}|/[0-9]{2})?)"
_WEEKDAY = "|".join(_WEEKDAYS)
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
    if seconds:
        sec = seconds[0]
        words += (", " + ("un minuto" if m == 1 else _italian_number(m) + " minuti")
                  + " e " + ("un secondo" if sec == 1 else _italian_number(sec) + " secondi"))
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
        if prefix or year or (abbreviation.lower() != "set" and (end or clock)):
            return (prefix or "") + day + _MONTH_ABBR[abbreviation.lower()] + (dot if end else "")
        return match[0]

    text = re.sub(rf"{_NUMBER_START}({_DATE_PREFIX})?((?:0?[1-9]|[12][0-9]|3[01])°?[ \t]+)"
                  rf"({'|'.join(_MONTH_ABBR)})\b(\.?)", month, text, flags=re.IGNORECASE)

    nearby_clock = rf"(?:(?:{_HOUR_PREFIX})?{_CLOCK}|{_HOUR_PREFIX}[0-9]{{1,2}}\.[0-9]{{2}})"

    def expand(match):
        prefix, first, last = match["prefix"] or "", match["first"], match["last"]
        short = first.count("/") == 1 and (not last or last.count("/") == 1)
        if short and not prefix:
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


def prepare(text):
    """Expand the few Italian forms the normalizer cannot infer from context."""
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
    return re.sub(r"\b([0-9]+)h(?=[0-9]|[ \t]+[0-9]+m\b)[ \t]*([0-9]+)m?\b", duration, text)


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

    def stream(self, name, text, marker, gone):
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
            audio = self.audio(proc, name, text, check)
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
            if not started:
                raise Unavailable(reason) from None
        finally:
            with self.lock:
                self.idle_since = time.monotonic()
            self.slot.release()

    def cancel(self, proc):
        return False


class Pocket(Manager):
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

    def audio(self, proc, name, text, check):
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


class Zonos(Manager):
    def launch(self):
        self.ready = Future()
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

    def _generate(self, proc, ready, name, text, emit, done):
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
        if ZONOS_LANGUAGES[name][1] == "it":      # its own normaliser spells the rest, but not these
            text = prepare(text)
        body = json.dumps({"text": text, "stream": True, "format": "pcm", "language": ZONOS_LANGUAGES[name][1],
                           "speaker_embedding_id": speakers[name]})
        conn = self._connect(port)
        try:
            conn.request("POST", "/v2/generate", body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise Unavailable(f"The ZONOS server refused generation (HTTP {response.status}).")
                rate = int(response.headers.get("X-Sample-Rate", "44100"))
                if rate <= 0:
                    raise Unavailable("The ZONOS server returned an invalid sample rate.")
                tail = b""
                while raw := response.read1(65536):
                    if done.is_set():       # the client left: closing the connection stops this generation, not the server
                        return
                    raw = tail + raw
                    end = len(raw) - len(raw) % 4
                    if end:
                        emit((rate, pcm16(raw[:end])))
                    tail = raw[end:]
                if tail or proc.poll() is not None:
                    raise Unavailable("The ZONOS audio stream ended unexpectedly.")
        finally:
            conn.close()

    def audio(self, proc, name, text, check):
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
                self._generate(proc, ready, name, text, emit, done)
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


def stream(identifier, text, gone=lambda: False):
    if identifier not in CATALOGUE:
        raise Refused("Unknown server voice.")
    _, engine, name = identifier.split(":")
    marker = state().get(engine)
    if not marker:
        raise Refused("This speech engine is not set up on the server Mac.")
    return MANAGERS[engine].stream(name, text, marker, gone)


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
