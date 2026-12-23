"""Prepare meeting audio and assemble a transcript using injected speech engines."""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

SAMPLE_RATE = 16_000
# `shaft listen on` links the ffmpeg its pinned imageio-ffmpeg wheel carries here (listen_setup.py): a Mac without admin
# rights has no Homebrew, so no other ffmpeg (issue #58).
VENV_FFMPEG = Path(__file__).resolve().parent.parent / ".venv-listen" / "bin" / "ffmpeg"
# Where a Homebrew ffmpeg lives, in case the process's PATH (a terminal's, a launchd job's) leaves it out.
PATH_EXTRA = ("/opt/homebrew/bin", "/usr/local/bin")
NO_FFMPEG = "ffmpeg is not installed: run `shaft listen on` on the SHAFT server (it installs one with Listen)."


class FfmpegMissing(ValueError):
    """No ffmpeg to decode with; the message says how to get one."""


def ffmpeg() -> str:
    """The one ffmpeg the worker and the speaker clips run: the one Listen's setup installed, else one on PATH or in
    Homebrew's folders. None: FfmpegMissing, never a bare "No such file" further down."""
    if VENV_FFMPEG.is_file() and os.access(VENV_FFMPEG, os.X_OK):   # is_file follows the link: a dangling one is none
        return str(VENV_FFMPEG)
    path = os.pathsep.join([os.environ.get("PATH", ""), *PATH_EXTRA])
    if found := shutil.which("ffmpeg", path=path):
        return found
    raise FfmpegMissing(NO_FFMPEG)


class DiarisationTurns(list):
    """Exclusive turns for ASR, with the original turns for clip selection."""

    def __init__(self, exclusive, original):
        super().__init__(exclusive)
        self.original = original


def normalize_caf(path: Path) -> bool:
    """Hide an empty CAF packet table that ffmpeg rejects for CBR audio.

    Renaming pakt to free is lossless because CBR needs no packet table.
    The meeting's recorded sha256 refers to the uploaded file.
    """
    try:
        with path.open("r+b", buffering=0) as source:
            if source.read(8) != b"caff\x00\x01\x00\x00":
                return False
            end = os.fstat(source.fileno()).st_size
            cbr = None
            packet_table = None
            while True:
                offset = source.tell()
                kind, size = struct.unpack(">4sq", source.read(12))
                payload = source.tell()
                remaining = end - payload
                if kind == b"data":
                    if size == -1:
                        size = remaining
                    if not (4 <= size <= remaining and cbr and packet_table is not None):
                        return False
                    source.seek(packet_table)
                    source.write(b"free")
                    os.fsync(source.fileno())
                    return True
                if not 0 <= size <= remaining:
                    return False
                if kind == b"desc":
                    if size != 32 or cbr is not None:
                        return False
                    bytes_per_packet, frames_per_packet = struct.unpack_from(">II", source.read(32), 16)
                    cbr = bytes_per_packet > 0 and frames_per_packet > 0
                elif kind == b"pakt":
                    if size < 24 or packet_table is not None or source.read(8) != bytes(8):
                        return False
                    packet_table = offset
                source.seek(payload + size)
    except (OSError, struct.error):
        return False


def decode(audio: Path, work: Path, mode: str, progress: Callable[[float], None] | None = None,
           audio_seconds: float = 0.0) -> list[Path]:
    """Decode the first audio stream to 16 kHz mono PCM for each meeting channel.

    Report the fraction decoded when the recording length is known."""
    normalize_caf(audio)
    try:
        binary = ffmpeg()
    except FfmpegMissing as e:
        raise FfmpegMissing(f"Audio decode failed: {e}") from None
    command = [binary, "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
               "-progress", "pipe:1", "-nostats", "-i", str(audio)]
    paths = []
    for index in range(2 if mode == "online" else 1):
        path = work / f"ch{index + 1}.wav"
        paths.append(path)
        command += ["-map", "0:a:0"]
        if mode == "online":
            command += ["-af", f"channelmap=map={index}:channel_layout=mono"]
        command += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(path)]
    # Drain progress as it arrives. A file keeps even a flood of ffmpeg errors from blocking its stdout.
    with tempfile.TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr)
        except FileNotFoundError:   # removed since ffmpeg() found it
            raise FfmpegMissing(f"Audio decode failed: {NO_FFMPEG}") from None
        with process:
            try:
                for line in process.stdout:
                    key, _, value = line.partition(b"=")
                    if progress is None or not audio_seconds or key != b"out_time_us":
                        continue
                    try:
                        fraction = int(value) / 1_000_000 / audio_seconds
                    except (ValueError, OverflowError):
                        continue
                    progress(min(1.0, max(0.0, fraction)))
                process.wait()
            except BaseException:
                process.kill()
                process.wait()
                raise
        if process.returncode:
            stderr.seek(max(0, stderr.seek(0, os.SEEK_END) - 2000))
            tail = stderr.read().decode(errors="replace").strip()
            raise ValueError(f"Audio decode failed (ffmpeg exit {process.returncode}): {tail}")
    return paths


def speech_seconds(intervals) -> float:
    """Count time with detected speech once, including overlapping channels or speakers."""
    total = last_end = 0.0
    for start, end in sorted(intervals):
        total += max(0, end - max(start, last_end))
        last_end = max(end, last_end)
    return total


def _clean_turns(turns):
    """Keep intervals with exactly one active label, including in overlapped speech."""
    events = defaultdict(list)
    for start, end, label in turns:
        events[start].append((label, 1))
        events[end].append((label, -1))
    active = {}
    previous = 0
    for at, changes in sorted(events.items()):
        if len(active) == 1 and at > previous:
            yield previous, at, next(iter(active))
        for label, delta in changes:
            active[label] = active.get(label, 0) + delta
            if not active[label]:
                del active[label]
        previous = at


def longest_clips(ranges):
    """Up to three 5–10 s clips of a speaker's clean speech, for naming; a speaker who never spoke 5 s alone gets
    their longest stretch of at least 1.5 s instead (review 2026-11-27: such a speaker had no clip to audition)."""
    ordered = sorted(ranges, key=lambda span: (span[0] - span[1], span[0]))
    clips = [[start, min(end, start + 10)] for start, end in ordered[:3] if end - start >= 5]
    if not clips and ordered and ordered[0][1] - ordered[0][0] >= 1.5:
        clips = [[ordered[0][0], ordered[0][1]]]
    return clips


# Whisper decodes 30-second windows. Speech is cut into chunks that fit one window, at pauses, so every chunk carries
# its context (both sides of the conversation) and no turn is decoded alone: a sub-second turn padded to 30 s with
# silence is where Whisper invents "Thank you" or "Bye-bye".
CHUNK_SECONDS = 28.0
PAD_SECONDS = 0.3
CONTEXT_CHARS = 300
# What was said this long before a chunk is not its context any more.
CONTEXT_GAP_SECONDS = 30.0

# A speaker change inside a phrase costs this much evidence; at a pause of PAUSE_SECONDS or more it is free.
SWITCH_COST = 2.0
PAUSE_SECONDS = 0.25
SEGMENT_GAP_SECONDS = 1.5
# Whisper's own test for a decoding stuck in a loop: text that zlib squeezes more than this is repetition, not speech.
COMPRESSION_RATIO = 2.4
# This many words in a row taken from the prompt are the prompt written out, not speech that happens to repeat it.
COPIED_WORDS = 8
LABEL_SECONDS = 0.4


def chunk_spans(turns, limit: float = CHUNK_SECONDS, pad: float = PAD_SECONDS):
    """Speech regions from every channel's turns, padded, joined, and packed into chunks of at most `limit` seconds
    that start and end in a pause (a longer stretch with no pause is cut into equal pieces)."""
    regions = []
    for start, end in sorted((max(0.0, start - pad), end + pad) for start, end, *_ in turns):
        if regions and start <= regions[-1][1]:
            regions[-1][1] = max(regions[-1][1], end)
        else:
            regions.append([start, end])
    chunks = []
    for start, end in regions:
        if chunks and end - chunks[-1][0] <= limit:
            chunks[-1][1] = end
            continue
        pieces = math.ceil((end - start) / limit - 1e-9)  # a stretch with no pause: equal pieces, no sliver at the end
        chunks.extend([start + (end - start) * i / pieces, start + (end - start) * (i + 1) / pieces]
                      for i in range(pieces))
    return [tuple(chunk) for chunk in chunks]


def _span_index(spans) -> tuple[list[float], list[float]]:
    """Merge a speaker's spans so overlapping turns count only once."""
    starts, ends = [], []
    for start, end in sorted((float(start), float(end)) for start, end in spans):
        if ends and start <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)
    return starts, ends


def _coverage(start, end, index) -> float:
    start, end = float(start), float(end)
    if end <= start:
        return 0.0
    starts, ends = index
    first = bisect_right(ends, start)
    stop = bisect_left(starts, end, lo=first)
    covered = sum(min(end, ends[i]) - max(start, starts[i]) for i in range(first, stop))
    return min(covered / max(end - start, 0.05), 1.0)


def attribute(words, speakers, evidence):
    """The likeliest speaker for each word: `evidence(word_index, speaker)` scores each, and a change of speaker
    inside a phrase costs SWITCH_COST (Viterbi), so a single word is not flipped by a stray timestamp.

    Making a change the diarisation supports cheaper (review 2026-11-27) was measured on a real 11-minute IT/EN call
    against a reference transcript: words given to the wrong side rose from 1.5% to 2.4% and sub-2 s segments from 21 to
    46, because diarisation's own stray turns then won words too. The flat cost stays."""
    if not words:
        return []
    score = {speaker: evidence(0, speaker) for speaker in speakers}
    back = []
    for index in range(1, len(words)):
        cost = SWITCH_COST if words[index]["start"] - words[index - 1]["end"] < PAUSE_SECONDS else 0.0
        step, came = {}, {}
        for speaker in speakers:
            best = max(speakers, key=lambda other: score[other] - (cost if other != speaker else 0))
            step[speaker] = score[best] - (cost if best != speaker else 0) + evidence(index, speaker)
            came[speaker] = best
        score = step
        back.append(came)
    speaker = max(speakers, key=score.get)
    path = [speaker]
    for came in reversed(back):
        speaker = came[speaker]
        path.append(speaker)
    return path[::-1]


def transcribe_meeting(meeting: dict, audio: Path, work: Path, sidecar: dict, engines, hints: str = "",
                       max_speakers: dict | None = None, progress=None) -> dict:
    """Diarise each channel, transcribe the meeting as one conversation, and give each word to its speaker.

    Engine word timestamps use seconds from the start of the recording. `hints` (names and terms) prompt the ASR.
    `max_speakers` ({channel: n}) caps a channel's speakers when the calendar says how many there can be.
    A reporter can provide `audio_seconds` for decode progress and `decoded(wav)` to read the recording length
    before diarisation."""
    if progress is not None:
        progress.step("decode")
    audio_seconds = getattr(progress, "audio_seconds", 0) or 0
    wavs = decode(audio, work, meeting["mode"], progress.within if audio_seconds > 0 else None, audio_seconds)
    if (decoded := getattr(progress, "decoded", None)) is not None:
        decoded(wavs[0])
    turns = []  # (start, end, speaker, channel)
    intervals = []
    embeddings = {}
    clean = defaultdict(list)
    for channel, wav in enumerate(wavs, 1):
        labels = {}
        prefix = "M" if channel == 1 else "S"
        cap = (max_speakers or {}).get(channel)
        options = {"max_speakers": cap} if cap else {}
        if progress is not None:
            diarised, vectors = _diarise_with_progress(engines, wav, options, progress)
        else:
            diarised, vectors = engines.diarise(wav, **options)
        original = getattr(diarised, "original", diarised)
        diarised = sorted((start, end, label) for start, end, label in diarised if end > start)
        # Number labels by their first turn of LABEL_SECONDS or more, then the rest by first turn, so a label keeps
        # its name (and a saved anonymisation) when a meeting is reprocessed.
        first = {}
        for start, end, label in diarised:
            key = (end - start < LABEL_SECONDS, start)
            first[label] = min(first.get(label, key), key)
        for label in sorted(first, key=first.get):
            labels[label] = f"{prefix}{len(labels) + 1}"
        for start, end, label in diarised:
            turns.append((start, end, labels[label], channel))
            intervals.append((start, end))
        embeddings.update({speaker: vectors[label] for label, speaker in labels.items() if label in vectors})
        for start, end, label in _clean_turns(original):
            if label in labels:
                clean[labels[label]].append((start, end))

    speech = speech_seconds(intervals)
    if not speech:
        raise ValueError("Diarisation detected no speech.")

    channel_of = {speaker: channel for _, _, speaker, channel in turns}
    spans = defaultdict(list)
    for start, end, speaker, _ in turns:
        spans[speaker].append((start, end))
    if len(wavs) > 1:
        if progress is not None:
            progress.step("mix")
        # Bring each channel's speech to the same loudness before mixing, then use loudness again to tell channels
        # apart: a word is louder, against that channel's own speech, on the channel it was spoken into.
        levels = {channel: _median(engines.loudness(wav, [(s, e) for s, e, _, c in turns if c == channel]))
                  for channel, wav in enumerate(wavs, 1)}
        source = work / "mix.wav"
        engines.mix(wavs, [1 / levels[channel] if levels[channel] else 0.0 for channel in range(1, len(wavs) + 1)],
                    source)
    else:
        source = wavs[0]

    words = []
    context = ""
    previous_end = None
    if progress is not None:
        progress.step("transcribe")
    chunks = chunk_spans(turns)
    total = sum(end - start for start, end in chunks) if progress is not None else 0.0
    done = 0.0
    for start, end in chunks:
        if previous_end is not None and start - previous_end > CONTEXT_GAP_SECONDS:
            context = ""
        prompt = " ".join(part for part in (hints.strip(), context[-CONTEXT_CHARS:].strip()) if part) or None
        # A decoding stuck in a loop is asked again with less to copy: without the previous chunk's words, then
        # with no prompt at all (bug 2026-12-02: one "Orbit... Orbit..." chunk became the next chunk's context,
        # which repeated it, for 41 minutes of a meeting, until a pause of more than CONTEXT_GAP_SECONDS).
        # The first decoding that neither loops nor copies its prompt is kept. A retry that hears nothing never
        # replaces a looped one that heard words, which is kept without its repeats (Codex review 2026-12-02: an empty retry dropped the chunk, and a meeting of
        # one chunk failed with "no words").
        tries = []
        for prompt in dict.fromkeys((prompt, hints.strip() or None, None)):
            # Decoding a second of audio on both sides of each chunk (review 2026-11-27) raised the word difference
            # on the same call from 15.4% to 16.3%: chunks are decoded as they are.
            result = engines.transcribe(source, start, end, prompt)
            # Whisper can place a word past the audio it was given; a word belongs to the chunk it starts in.
            heard = [word for word in result["words"] if word["w"] and start <= word["start"] < end]
            looped = repetitive(_spoken(heard)) or copied(_spoken(heard), prompt)
            tries.append((result, heard, looped))
            if not looped:
                break
        result, heard, looped = next((t for t in tries if t[1] and not t[2]), None) or next(
            (t for t in tries if t[1]), tries[0])
        if looped:
            heard = collapse_loops(heard)   # every prompt looped: the repeats are dropped, the first said is kept
        if heard:
            heard[0] = {**heard[0], "raw": " " + heard[0].get("raw", heard[0]["w"]).lstrip()}
        words.extend({**word, "lang": result["lang"]} for word in heard)
        # The next chunk's context is what was kept here, never the decoder's whole text (review 2026-11-27: words
        # it heard outside the chunk, or a chunk with none kept, still steered the next one). A chunk that looped
        # passes nothing on, and neither does a context that became repetitive over several short chunks.
        context = "" if looped or not heard else context + _spoken(heard)
        if repetitive(context[-CONTEXT_CHARS:]):
            context = ""
        previous_end = end
        if progress is not None:
            done += end - start
            progress.within(done / total)

    if progress is not None:
        progress.step("finish")
    loud = {}
    if len(wavs) > 1:
        for channel, wav in enumerate(wavs, 1):
            values = engines.loudness(wav, [(max(0.0, w["start"] - 0.05), w["end"] + 0.05) for w in words])
            loud[channel] = [math.log(value / levels[channel] + 1e-3) if levels[channel] else -7.0 for value in values]

    coverage = {speaker: _span_index(ranges) for speaker, ranges in spans.items()}

    def evidence(index, speaker):
        word = words[index]
        energy = loud[channel_of[speaker]][index] if loud else 0.0
        return 2 * _coverage(word["start"], word["end"], coverage[speaker]) + energy

    segments = []
    for word, speaker in zip(words, attribute(words, sorted(spans), evidence)):
        row = segments[-1] if segments else None
        entry = {"w": word["w"], "start": word["start"], "end": word["end"]}
        raw = word.get("raw", " " + word["w"])
        if (row and row["speaker"] == speaker and row["lang"] == word["lang"]
                and word["start"] - row["end"] < SEGMENT_GAP_SECONDS):
            row["words"].append(entry)
            row["raw"].append(raw)
            row["end"] = max(row["end"], word["end"])
        else:
            segments.append({"start": word["start"], "end": word["end"], "channel": channel_of[speaker],
                             "speaker": speaker, "lang": word["lang"], "words": [entry], "raw": [raw]})
    for row in segments:
        row["text"] = "".join(row.pop("raw")).strip()

    count = sum(len(row["text"].split()) for row in segments)
    if speech >= 10 and count * 30 < speech:
        raise ValueError(f"ASR word count was {count} for {speech:.1f} seconds of detected speech "
                         "(expected at least 1 word per 30 seconds).")
    if not count:
        raise ValueError("ASR produced no words for the detected speech.")

    # Speaking time and voice clips come from the diarised turns of each speaker who said something.
    speakers = {}
    for row in segments:
        if row["speaker"] not in speakers:
            label = row["speaker"]
            speakers[label] = {"channel": row["channel"], "seconds": sum(end - start for start, end in spans[label]),
                               "clips": longest_clips(clean[label])}
    return {"meeting": meeting["id"], "segments": segments,
            "gaps": sidecar.get("gaps", []), "speakers": speakers, "processed_with": engines.processed_with,
            "_embeddings": {label: embeddings[label] for label in speakers if label in embeddings}}


def _spoken(words) -> str:
    return "".join(word.get("raw", " " + word["w"]) for word in words)


def repetitive(text: str) -> bool:
    """Whether text is a decoding loop, by Whisper's own compression-ratio test."""
    data = text.strip().encode()
    return bool(data) and len(data) / len(zlib.compress(data)) > COMPRESSION_RATIO


def _normal(text: str) -> list[str]:
    return [key for word in text.split() if (key := "".join(char for char in word.casefold() if char.isalnum()))]


def copied(text: str, prompt: str | None, least: int = COPIED_WORDS) -> bool:
    """Whether the decoder wrote out its prompt instead of the audio: `least` or more words of the chunk, in a row,
    are a run of the prompt (Codex review 2026-12-02: a whole copied sentence is no loop by compression, and passed
    itself on from chunk to chunk)."""
    said, given = _normal(text), _normal(prompt or "")
    if len(said) < least or len(given) < least:
        return False
    runs = {tuple(given[i:i + least]) for i in range(len(given) - least + 1)}
    return any(tuple(said[i:i + least]) in runs for i in range(len(said) - least + 1))


def _loop_key(word: dict) -> str:
    return "".join(char for char in word["w"].casefold() if char.isalnum())


def collapse_loops(words, longest: int = 4, times: int = 3) -> list:
    """Keep the first of a phrase of up to `longest` words said `times` or more times in a row, drop the repeats.
    Used only on a chunk that looped with every prompt, where the repeats are the decoder's, not the speaker's."""
    keys = [_loop_key(word) for word in words]
    kept, index = [], 0
    while index < len(words):
        for size in range(1, longest + 1):
            phrase = keys[index:index + size]
            if len(phrase) < size or not all(phrase):
                continue
            count = 1
            while keys[index + count * size:index + (count + 1) * size] == phrase:
                count += 1
            if count >= times:
                kept.extend(words[index:index + size])
                index += count * size
                break
        else:
            kept.append(words[index])
            index += 1
    return kept


def _diarise_with_progress(engines, wav, options, progress):
    progress.step("segment")
    embedding = False

    def hook(step_name, artifact, file=None, total=None, completed=None):
        nonlocal embedding
        if step_name == "embeddings":
            if not embedding:
                embedding = True
                progress.step("embed")
        elif step_name != "segmentation" or embedding:
            return
        if total and completed is not None:
            progress.within(completed / total)

    result = engines.diarise(wav, hook=hook, **options)
    if not embedding:
        # A channel can finish without any embeddings.
        progress.step("embed")
    return result


def _median(values) -> float:
    values = sorted(values)
    if not values:
        return 0.0
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def _clock(seconds) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def render_markdown(transcript: dict) -> str:
    lines = []
    for row in transcript["segments"]:
        label = row["speaker"]
        name = transcript["speakers"].get(label, {}).get("name") or f"Speaker {label} (unknown)"
        lines.append((row["start"], f'{_clock(row["start"])} {name}: {" ".join(row["text"].splitlines())}'))
    lines.extend((gap["start"], f'[gap {_clock(gap["start"])}-{_clock(gap["end"])}: {gap["reason"]}]')
                 for gap in transcript["gaps"])
    return "".join(line + "\n" for _, line in sorted(lines, key=lambda item: item[0]))
