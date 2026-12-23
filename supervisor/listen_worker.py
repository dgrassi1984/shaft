"""Process the meeting queue serially from the dedicated Listen venv."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import tempfile
import time
import wave
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import calendar as gcal
from . import core, google, listen_pipeline, meetings, speakers
from .core import knob
from .version import record_service

DIARISATION = "pyannote/speaker-diarization-community-1"
ASR = "mlx-community/whisper-large-v3-turbo"
# Varying Whisper prompt lengths leave buffers the next chunk rarely reuses. Listen reached 37 GB by 2026-12-10.
# With this cap, 45 chunks used 2.8 GB total vs. 8.8 GB and took 190 s vs. 182 s.
CACHE_BYTES = 512 * 1024 ** 2
POLL_SECONDS = 3
LANGUAGES, _ = knob(
    "SHAFT_LISTEN_LANGUAGES", "it,en", lambda s: tuple(x.strip().lower() for x in s.split(",") if x.strip()),
    "the languages meetings are spoken in, comma-separated (Whisper codes): a chunk heard as another language is "
    "transcribed again in each of these and the likelier kept", group="Meetings", services=("listen",), web=False)
VOCABULARY, _ = knob(
    "SHAFT_LISTEN_VOCABULARY", "", lambda s: tuple(x.strip() for x in s.split(",") if x.strip()),
    "names and terms meetings use that speech recognition should spell as written (product names, jargon, "
    "places), comma-separated; the speaker gallery's names are added on their own", group="Meetings",
    services=("listen",), web=False)
# A chunk read below this mean log-probability is decoded again in the meeting's other language(s).
UNSURE_LIKELIHOOD = -1.0
LOG = logging.getLogger(__name__)

# Seeds in work seconds per audio second, replaced after the first measured meeting for each step.
SEED_RATES = {"decode": 0.005, "segment": 0.02, "embed": 0.06, "mix": 0.003, "transcribe": 0.12, "finish": 0.01}
STAGES = {"decode": "decoding", "segment": "speakers", "embed": "speakers", "mix": "transcribing",
          "transcribe": "transcribing", "finish": "finishing"}
RATE_HISTORY = 5
PROGRESS_INTERVAL = 2
# Measure the pace of post-decode work only after a minute of expected work is done.
PACE_AFTER_SECONDS = 60


def _read_rates(path: Path) -> dict:
    try:
        history = json.loads(path.read_bytes())
        if not isinstance(history, dict):
            return {}
        rates = {}
        for name in SEED_RATES.keys() & history.keys():
            samples = history[name]
            if not isinstance(samples, list):
                return {}
            if not all(type(rate) in (float, int) and 0 < float(rate) < float("inf") for rate in samples):
                return {}
            rates[name] = samples[-RATE_HISTORY:]
        return rates
    except (OSError, ValueError, OverflowError, RecursionError):
        return {}


class Progress:
    def __init__(self, row: dict):
        self.meeting_id = row["id"]
        self.path = meetings._root() / ".listen-rates.json"
        self.history = _read_rates(self.path)
        speakers = ("segment", "embed")
        self.plan = (("decode", *speakers, *speakers, "mix", "transcribe", "finish") if row["mode"] == "online"
                     else ("decode", *speakers, "transcribe", "finish"))
        self.rates = [median(samples) if (samples := self.history.get(name)) else SEED_RATES[name]
                      for name in self.plan]
        self.audio_seconds = 0.0
        if row.get("ended") and row.get("started"):
            start, end = (datetime.fromisoformat(row[key]) for key in ("started", "ended"))
            self.audio_seconds = max(0.0, (end - start).total_seconds())
        self.durations = []
        self.position = -1
        self.fraction = 0.0
        self.last_write = float("-inf")
        self.last_stage = None
        self.off = False

    def decoded(self, wav: Path) -> None:
        # Decode writes PCM, so the WAV header gives its length without loading the audio.
        try:
            with wave.open(str(wav), "rb") as source:
                self.audio_seconds = source.getnframes() / source.getframerate()
        except (OSError, EOFError, wave.Error) as error:
            LOG.warning("%s: could not read audio duration for progress: %s", self.meeting_id, error)

    def step(self, name: str) -> None:
        now = time.monotonic()
        if self.position < 0:
            self.started = now
        else:
            self.durations.append(now - self.step_started)
        self.position += 1
        self.step_started = now
        self.step_fraction = 0.0
        if self.position >= len(self.plan) or self.plan[self.position] != name:
            # The pipeline took steps this plan does not know: say nothing rather than a wrong figure, and learn
            # no rates from it. Progress never fails a transcription.
            if not self.off:
                LOG.warning("%s: step %s is not in the progress plan %s", self.meeting_id, name, self.plan)
            self.off = True
            return
        self._report(STAGES[name], now)

    def within(self, fraction: float) -> None:
        if self.off:
            return
        self.step_fraction = min(1.0, max(self.step_fraction, fraction))
        self._report(STAGES[self.plan[self.position]], time.monotonic())

    def _report(self, stage: str, now: float) -> None:
        if stage == self.last_stage and now - self.last_write < PROGRESS_INTERVAL:
            return
        self.last_stage, self.last_write = stage, now
        try:
            # One second keeps the step weights available when the recording has no end timestamp yet.
            expected = [rate * (self.audio_seconds or 1.0) for rate in self.rates]
            current = expected[self.position]
            future = sum(expected[self.position + 1:])
            elapsed = now - self.started
            # A slow step takes more of the meeting's processing time than history predicted. Limit the
            # extrapolation from its first few percent, when startup time can dominate the measured pace.
            current_total = max(current, (now - self.step_started) / max(0.05, self.step_fraction))
            remaining = current_total * (1 - self.step_fraction)
            # Decode's CPU and disk pace says little about the steps that follow it.
            if self.position > 0:
                expected_done = sum(expected[1:self.position]) + current * self.step_fraction
                if expected_done >= PACE_AFTER_SECONDS:
                    future *= (elapsed - self.durations[0]) / expected_done
            remaining += future
            total = elapsed + remaining
            self.fraction = min(1.0, max(self.fraction, elapsed / total)) if total else self.fraction
            eta = int(remaining) if elapsed > 0 else None
            meetings.set_progress(self.meeting_id, {"stage": stage, "fraction": self.fraction, "eta_seconds": eta})
        except meetings.Missing:
            pass
        except Exception as error:
            LOG.warning("%s: could not save progress: %s", self.meeting_id, error)

    def complete(self) -> None:
        self.durations.append(time.monotonic() - self.step_started)
        if self.off or not self.audio_seconds or len(self.durations) != len(self.plan):
            return
        # The worker holds the Listen lock, so it is the only writer of this history.
        for name, duration in zip(self.plan, self.durations, strict=True):
            if duration > 0:
                samples = self.history.setdefault(name, [])
                samples.append(duration / self.audio_seconds)
                del samples[:-RATE_HISTORY]
        try:
            with meetings._atomic_output(self.path) as out:
                out.write(meetings._json_bytes(self.history))
        except (OSError, ValueError) as error:
            LOG.warning("%s: could not save progress rates: %s", self.meeting_id, error)


# Room for the hints in the prompt; what was just said follows them (listen_pipeline.CONTEXT_CHARS).
HINT_CHARS = 400


def hints(people=(), vocabulary="") -> str:
    """The words the ASR is prompted with: SHAFT_LISTEN_VOCABULARY, the gallery's people, the meeting's invitees and
    its own vocabulary, in that order. Whisper keeps the end of a long prompt, so the meeting's own words come last,
    and the general ones are dropped first when the hints outgrow HINT_CHARS (Codex review 2026-11-27: a large
    gallery pushed the meeting's own terms out). Each is one line, without Whisper's special-token marks (an
    invitee's name is text someone else wrote)."""
    own = [term.strip() for term in str(vocabulary or "").split(",")]
    clean = [" ".join(term.replace("<|", "").replace("|>", "").split()) for term in
             [*VOCABULARY, *speakers.known_names(), *people, *own]]
    terms = list(reversed(dict.fromkeys(term for term in reversed(clean) if term)))   # a repeat keeps its last place
    while terms and len(", ".join(terms)) > HINT_CHARS:
        terms.pop(0)
    return ", ".join(terms) + "." if terms else ""


def _when(point: dict) -> datetime | None:
    """A timed event's start or end as an aware datetime (an offset, else its named time zone), or None."""
    try:
        moment = datetime.fromisoformat(point["dateTime"])
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo(point["timeZone"]))
        return moment
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        return None


def calendar_event(row: dict) -> tuple[dict | None, str | None]:
    """The calendar event the recording overlaps most (timed, not declined) on the primary calendar of the account the
    meeting is filed under, or of every logged-in account when it is not filed yet, with the account it came from;
    (None, None) when there is none. The title is an extra: a calendar that cannot be read is logged, never fails the
    meeting, and the meeting keeps its own title."""
    if not row.get("ended"):
        return None, None
    started, ended = (datetime.fromisoformat(row[key]) for key in ("started", "ended"))
    found = []
    for alias in [row["account"]] if row.get("account") else sorted(google.accounts()):
        try:
            account = google.Account(alias, core.secrets_env()).require(google.CALENDAR)
            items, _ = gcal.events(account, "primary", started, ended)
        except Exception as error:  # noqa: BLE001 -- any failure here only costs the title
            LOG.warning("%s: calendar of %s not read for the title: %s: %s", row["id"], alias,
                        type(error).__name__, error)
            continue
        for event in items:
            start, end = _when(event.get("start") or {}), _when(event.get("end") or {})
            if start and end and gcal.own_response(event) != "declined":
                found.append(((min(end, ended) - max(start, started)).total_seconds(), alias, event))
    seconds, alias, event = max(found, key=lambda item: item[0], default=(0, None, None))
    if seconds <= 0:
        return None, None
    # As long an overlap on another account's calendar: the event names the meeting, but which account it belongs to
    # is unknown, so it is not filed (review 2026-11-27: a personal and a work event in the same hour).
    if any(other != alias and abs(overlap - seconds) < 60 for overlap, other, _ in found):
        return event, None
    return event, alias


class Engines:
    def __init__(self):
        self.pipeline = None
        self._mlx_cache_configured = False

    @property
    def processed_with(self) -> dict:
        return {"diarisation": DIARISATION, "asr": ASR,
                "versions": {name: version(name) for name in ("pyannote.audio", "mlx-whisper", "soundfile", "numpy")}}

    def diarise(self, wav: Path, max_speakers: int | None = None, hook=None):
        import soundfile
        import torch
        from pyannote.audio import Pipeline

        if self.pipeline is None:
            token = core.secrets_env().get("HF_TOKEN")
            if not token:
                raise ValueError("Set the supervisor's HF_TOKEN to load the gated diarisation model.")
            try:
                pipeline = Pipeline.from_pretrained(DIARISATION, token=token)
            except Exception as error:
                raise ValueError(f"Could not load the diarisation model: {str(error).replace(token, '[redacted]')}") from None
            if pipeline is None:
                raise ValueError("Could not load the diarisation model. Check HF_TOKEN and accept the model conditions.")
            if torch.backends.mps.is_available():
                pipeline.to(torch.device("mps"))
            self.pipeline = pipeline
        samples, rate = soundfile.read(wav, dtype="float32")
        if not len(samples):
            raise ValueError("Audio decode yielded no samples.")
        options = {"max_speakers": max_speakers} if max_speakers else {}
        audio = {"waveform": torch.from_numpy(samples[None, :]), "sample_rate": rate}
        try:
            result = self.pipeline(audio, hook=hook, **options)
        finally:
            if torch.backends.mps.is_available():
                torch.mps.empty_cache()
        turns = listen_pipeline.DiarisationTurns(
            [(turn.start, turn.end, label) for turn, label in result.exclusive_speaker_diarization],
            [(turn.start, turn.end, label) for turn, label in result.speaker_diarization],
        )
        labels = result.speaker_diarization.labels()
        vectors = result.speaker_embeddings if labels else ()
        return turns, dict(zip(labels, vectors, strict=True))

    def loudness(self, wav: Path, spans) -> list[float]:
        """Root-mean-square level of each (start, end) span of a channel."""
        import numpy
        import soundfile

        samples, rate = soundfile.read(wav, dtype="float32")
        levels = []
        for start, end in spans:
            piece = samples[round(start * rate):round(end * rate)]
            levels.append(float(numpy.sqrt(numpy.mean(piece * piece))) if len(piece) else 0.0)
        return levels

    def mix(self, wavs, weights, out: Path) -> None:
        """Sum the channels, each scaled by its weight, peak-normalised, into one mono file."""
        import numpy
        import soundfile

        channels = [soundfile.read(wav, dtype="float32") for wav in wavs]
        length = min(len(samples) for samples, _ in channels)
        mixed = sum(samples[:length] * weight for (samples, _), weight in zip(channels, weights, strict=True))
        peak = float(numpy.abs(mixed).max()) if length else 0.0
        soundfile.write(out, (mixed * (0.9 / peak) if peak else mixed).astype("float32"), channels[0][1],
                        subtype="PCM_16")

    def transcribe(self, wav: Path, start: float, end: float, prompt: str | None = None) -> dict:
        import mlx_whisper
        import soundfile

        first, last = (round(at * listen_pipeline.SAMPLE_RATE) for at in (start, end))
        with soundfile.SoundFile(wav) as source:
            source.seek(min(first, len(source)))
            samples = source.read(last - first, dtype="float32")
        if not len(samples):
            raise ValueError("A speech chunk lies outside the decoded audio.")
        options = {"path_or_hf_repo": ASR, "word_timestamps": True, "verbose": None, "initial_prompt": prompt,
                   "condition_on_previous_text": False}
        if not self._mlx_cache_configured:
            import mlx.core as mx

            mx.set_cache_limit(CACHE_BYTES)
            self._mlx_cache_configured = True
        result = mlx_whisper.transcribe(samples, **options)
        if LANGUAGES and (result["language"] not in LANGUAGES
                          or (len(LANGUAGES) > 1 and _likelihood(result) < UNSURE_LIKELIHOOD)):
            # A chunk is sometimes heard as a third language (a spoken "Allora." as Portuguese), or decoded unsure in
            # one of the meeting's languages when it was the other (review 2026-11-27): ask in each of them and keep
            # the likeliest reading.
            tries = [mlx_whisper.transcribe(samples, **options, language=code) for code in LANGUAGES
                     if code != result["language"]]
            result = max([result, *tries] if result["language"] in LANGUAGES else tries, key=_likelihood)
        offset = first / listen_pipeline.SAMPLE_RATE
        # "raw" keeps Whisper's own spacing ("c'" + "è" is one word on the page); the transcript stores "w".
        words = [{"w": word["word"].strip(), "raw": word["word"], "start": offset + word["start"],
                  "end": offset + word["end"]} for segment in result["segments"] for word in segment.get("words", [])]
        return {"text": result["text"], "lang": result["language"], "words": words}


def _likelihood(result: dict) -> float:
    """Mean log-probability over the segments, weighted by their length; no segment is the least likely."""
    segments = result.get("segments") or []
    total = sum(max(s["end"] - s["start"], 0.01) for s in segments)
    return sum(s.get("avg_logprob", -10) * max(s["end"] - s["start"], 0.01) for s in segments) / total if total else -99


def speaker_caps(row: dict) -> dict:
    """At most how many speakers each channel can hold, from the people besides the operator that the operator gave
    for this meeting (`others`; review 2026-11-27: one remote voice split into S1 and S2). Online, the system channel
    holds them; in person, the microphone holds them and the operator. Never from the calendar on its own: two people
    behind one invitation would be merged into one voice, which nothing undoes, while a split one is merged in the
    app (Codex review 2026-11-27)."""
    others = row.get("others")
    if not isinstance(others, int) or others < 1:
        return {}
    return {2: others} if row.get("mode") == "online" else {1: others + 1}


def recover() -> None:
    for row in meetings.list_meetings():
        if row["state"] == "processing":
            try:
                meetings.recover_processing(row["id"])
            except meetings.Missing:
                continue  # Deleted after the scan.


def recorder_problems(folder: Path) -> list[str]:
    """The problems the recording device wrote in the sidecar, or none when it is missing or unreadable."""
    try:
        return _recorder_problems(json.loads((folder / "sidecar.json").read_bytes()))
    except (OSError, ValueError, AttributeError, RecursionError):
        return []


def _recorder_problems(sidecar: dict) -> list[str]:
    problems = sidecar.get("problems")
    return [str(p) for p in problems if str(p).strip()] if isinstance(problems, list) else []


def _recording_warnings(sidecar: dict) -> list[str]:
    warnings = _recorder_problems(sidecar)
    lost = sidecar.get("seconds_lost")
    if type(lost) in (int, float) and 0 < lost < float("inf"):
        amount = f"{lost:g}" if isinstance(lost, float) else str(lost)
        # The Mac recorder reports failed writes rounded to one decimal place.
        rounded = f"{lost:.1f}" if isinstance(lost, float) else f"{lost}.0"
        reported = tuple(f"{value} s of audio {reason}" for value in (amount, rounded)
                         for reason in ("were lost", "could not be written"))
        if not any(problem.strip().casefold().startswith(reported) for problem in warnings):
            warnings.append(f"{amount} s of audio were lost")
    return warnings


def process_next(engines) -> bool:
    for row in reversed(meetings.list_meetings()):
        if row["state"] != "queued":
            continue
        meeting_id = row["id"]
        try:
            meetings.set_state(meeting_id, "processing")
            LOG.info("%s processing", meeting_id)
            folder = meetings._root() / meeting_id
            audio = meetings._require_audio(folder, row)
            sidecar = json.loads((folder / "sidecar.json").read_bytes())
            event, alias = calendar_event(row)
            title = " ".join(str((event or {}).get("summary") or "").split())
            filed = bool(alias and not row.get("account") and meetings.file_from_calendar(meeting_id, alias))
            if title and row.get("title_auto"):
                meetings.name_from_calendar(meeting_id, title, alias if filed else row.get("account"))
            if event:
                from . import event_threads
                meetings.link_event(meeting_id, event_threads.key(event))
            invited = [person for person in (event or {}).get("attendees") or [] if not person.get("resource")]
            people = [person["displayName"] for person in invited if person.get("displayName")]
            progress = Progress(row)
            with tempfile.TemporaryDirectory(dir=meetings._root(), prefix=".listen-work-") as work:
                transcript = listen_pipeline.transcribe_meeting(
                    row, audio, Path(work), sidecar, engines,
                    hints(people, row.get("vocabulary")), speaker_caps(row), progress=progress)
            transcript["warnings"] = _recording_warnings(sidecar)
            # The invitees' names, for naming its unknown speakers in the apps.
            transcript["attendees"] = people
            speakers.complete_processing(meeting_id, transcript, transcript.pop("_embeddings"))
            try:
                progress.complete()
            except Exception as error:   # the meeting is ready: learning the rates must not mark it failed
                LOG.warning("%s: could not learn progress rates: %s", meeting_id, error)
            LOG.info("%s ready", meeting_id)
        except meetings.Missing:
            return True
        except Exception as error:
            message = str(error) or type(error).__name__
            problems = recorder_problems(meetings._root() / meeting_id)
            if problems:  # what the recording device said first: ffmpeg only sees the file it left (bug 2026-11-27)
                message = "The recording device reported: " + "; ".join(problems) + ". " + message
            try:
                meetings.set_state(meeting_id, "failed", error=message)
            except meetings.Missing:
                return True
            LOG.error("%s failed: %s", meeting_id, message)
        return True
    return False


def main() -> int:
    logging.basicConfig(format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    LOG.setLevel(logging.INFO)
    os.environ["PYANNOTE_METRICS_ENABLED"] = "0"
    root = meetings._root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".listen.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.error("A Listen worker is already running.")
            return 1
        for work in root.glob(".listen-work-*"):
            shutil.rmtree(work)
        recover()
        meetings.deliver_owed()
        record_service("listen", {"diarisation": DIARISATION, "asr": ASR})
        LOG.info("Listen started, polling every %ss with %s and %s",
                 POLL_SECONDS, DIARISATION, ASR)
        engines = Engines()
        while True:
            if not process_next(engines):
                time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
