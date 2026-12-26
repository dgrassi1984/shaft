"""An even volume for a streamed voice. ZONOS says each sentence on its own, and two in a row can be 10 dB apart. Each
sentence is brought near one level while it streams: the level of what has come of it so far sets the gain, which then
moves slowly, so the rise and fall inside a sentence stays. The first sentence of a reply is waited for, so it is never
held back; the apps ask for the next ones while it plays, so those can be listened to for a moment first."""
from __future__ import annotations

import array
import math
import sys
import time

TARGET_DB = -23.0      # ZONOS's own average over Italian sentences
GAIN_DB = (-8.0, 12.0)
BLOCK_S = 0.01
ENOUGH_S = 2.0         # voiced sound after which the first gain is chosen
LEAST_S = 0.1          # ... or this much, once WAIT_S have passed since the first audio
WAIT_S = 0.3
MEMORY_S = 0.3         # how much voiced sound the level is taken over: ZONOS also fades within a sentence
SLEW_DB_S = (60.0, 10.0)       # how fast the gain may go down and up: a sudden loud word is felt at once
FLOOR = 0.003 ** 2     # power: quieter than -50 dBFS is no voice
BELOW = 0.02           # nor is what is 17 dB under the sentence's level: a pause, a breath
KNEE = 0.7             # peaks above it are rounded off instead of clipped


def _limited(x: float) -> float:
    size = abs(x)
    if size <= KNEE:
        return x
    return math.copysign(KNEE + (1 - KNEE) * math.tanh((size - KNEE) / (1 - KNEE)), x)


class Leveler:
    """One sentence of float32 little-endian mono audio: `feed` returns what is ready, `finish` the rest."""

    def __init__(self, rate: int, later: bool = False):
        self.since: float | None = None
        self.block = max(1, round(rate * BLOCK_S))
        self.samples = array.array("f")      # not yet a whole block
        self.held: list[array.array] = []    # blocks waiting for the first gain
        self.power = 0.0      # its level so far
        self.voiced = 0
        self.gain: float | None = None if later else 0.0       # in dB: a first sentence starts with none

    def feed(self, raw: bytes) -> bytes:
        new = array.array("f")
        new.frombytes(raw)
        if sys.byteorder != "little":
            new.byteswap()
        self.samples.extend(x if math.isfinite(x) else 0.0 for x in new)
        out = array.array("f")
        whole = len(self.samples) - len(self.samples) % self.block
        for i in range(0, whole, self.block):
            self._block(self.samples[i:i + self.block], out)
        del self.samples[:whole]
        self.since = self.since or time.monotonic()
        voiced = self.voiced * BLOCK_S
        if self.gain is None and (voiced >= ENOUGH_S or len(self.held) * BLOCK_S >= 2 * ENOUGH_S
                                  or voiced >= LEAST_S and time.monotonic() - self.since >= WAIT_S):
            self._start(out)
        return self._bytes(out)

    def finish(self) -> bytes:
        out = array.array("f")
        if self.gain is None:
            self._start(out)
        self._apply(self.samples, self.gain, self.gain, out)
        self.samples = array.array("f")
        return self._bytes(out)

    def _wanted(self) -> float:
        if not self.voiced:
            return 0.0
        return max(GAIN_DB[0], min(GAIN_DB[1], TARGET_DB - 10 * math.log10(self.power)))

    def _block(self, block: array.array, out: array.array) -> None:
        power = sum(x * x for x in block) / len(block)
        if self.gain is None:
            self.voiced += power > FLOOR
            self.held.append(block)
            return
        voiced = power > max(FLOOR, self.power * BELOW)
        if voiced:
            self.voiced += 1
            self.power += (power - self.power) / min(self.voiced, MEMORY_S / BLOCK_S)
        before, (down, up) = self.gain, SLEW_DB_S
        if voiced:
            up = down if self.voiced * BLOCK_S <= MEMORY_S else up      # it settles within the first word
            self.gain += max(-down * BLOCK_S, min(up * BLOCK_S, self._wanted() - self.gain))
        self._apply(block, before, self.gain, out)

    def _start(self, out: array.array) -> None:
        powers = sorted(p for b in self.held if (p := sum(x * x for x in b) / len(b)) > FLOOR)
        loud = powers[len(powers) * 9 // 10] if powers else 0.0      # one click is no measure of a sentence
        powers = [min(p, loud) for p in powers if p > loud * BELOW]
        self.voiced, self.power = len(powers), sum(powers) / max(1, len(powers))
        self.gain = self._wanted()
        for block in self.held:
            self._apply(block, self.gain, self.gain, out)
        self.held = []

    @staticmethod
    def _apply(block, before: float, after: float, out: array.array) -> None:
        a, b = 10 ** (before / 20), 10 ** (after / 20)
        step = (b - a) / max(1, len(block))
        out.extend(_limited(x * (a + step * i)) for i, x in enumerate(block))

    @staticmethod
    def _bytes(out: array.array) -> bytes:
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()
