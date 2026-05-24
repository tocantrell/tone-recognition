"""
Note tracking and scoring engine.

Receives raw (freq_hz, rms) samples from the audio thread and:
  1. Aggregates them into stable note events (ignoring transients).
  2. Compares each note event against the reference sequence.
  3. Scores on pitch accuracy without requiring a fixed BPM.
  4. Silently ignores brief wrong notes (string scratches during transitions).

Key design choices
──────────────────
• A "confirmed note" requires the pitch to be stable for ≥ CONFIRM_MS.
  Sub-threshold glitches that happen while the bow crosses a string are
  invisible to the scorer.
• A sustained wrong note is only flagged as an error if it lasts longer
  than TRANSIENT_MS _and_ the reference index hasn't advanced.  Short
  wrong-notes (80–200 ms) are logged as "transient" — shown to the UI
  in a muted colour but not counted against the score.
• Intonation is judged in cents.  ±ACCEPT_CENTS = correct (green),
  ±CLOSE_CENTS = close (yellow), beyond = wrong (red).
• Tempo is never assumed — the student may play at any speed.
"""

import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import List, Optional, Deque

from .abc_parser import Note, freq_to_cents_from, midi_to_name, freq_to_midi_float

# ── tuneable constants ────────────────────────────────────────────────────────
CONFIRM_MS    = 60     # ms a pitch must be stable before it is "started"
TRANSIENT_MS  = 180    # ms; wrong notes shorter than this are silently ignored
MIN_NOTE_MS   = 40     # ms; anything shorter than this is always ignored
SILENCE_MS    = 250    # ms of silence before we end the current note
ACCEPT_CENTS  = 75     # ± cents → correct (green)
CLOSE_CENTS   = 150    # ± cents → close (yellow); beyond = wrong (red)
SEMITONE_CENTS = 100   # sanity constant

HOP_MS = 512 / 44100 * 1000   # ≈ 11.6 ms per analysis frame


class Verdict(Enum):
    CORRECT   = auto()   # within ACCEPT_CENTS of target
    CLOSE     = auto()   # within CLOSE_CENTS  of target
    WRONG     = auto()   # sustained wrong note
    TRANSIENT = auto()   # brief wrong note — silently ignored
    REST      = auto()   # rest note in the reference


@dataclass
class NoteEvent:
    """Represents one note played by the student."""
    midi_detected: int
    name_detected: str
    freq_detected: float
    cents_error: float       # positive = sharp, negative = flat
    duration_ms: float
    verdict: Verdict
    ref_note: Optional[Note]   # which reference note this was matched to
    ref_index: int


# ── state machine ─────────────────────────────────────────────────────────────

class _State(Enum):
    IDLE      = auto()   # nothing heard yet
    CONFIRM   = auto()   # pitch seen, waiting for stability
    SUSTAINED = auto()   # stable note in progress
    SILENCE   = auto()   # brief silence between notes


class NoteAnalyzer:
    """
    Call update(freq, rms, ts) with every audio frame.
    The returned NoteEvent (or None) can be passed straight to the UI.
    """

    def __init__(self, reference_notes: List[Note]):
        # Filter out rest notes from the comparison sequence, but keep their
        # positions so we can skip them automatically.
        self._reference   = reference_notes
        self._ref_play    = [n for n in reference_notes if not n.is_rest]
        self._ref_idx     = 0    # index into _ref_play

        self._state       = _State.IDLE
        self._cur_midi: Optional[int] = None
        self._note_start  = 0.0   # monotonic time of note onset
        self._silence_start = 0.0
        self._confirm_start = 0.0
        self._confirm_midi: Optional[int] = None

        # Rolling pitch buffer for stability check
        self._pitch_buf: Deque[int] = deque(maxlen=6)

        self._events: List[NoteEvent] = []
        self._score_correct   = 0
        self._score_total     = 0
        self._score_transient = 0

        self._started = False   # has the student played any sound yet?

    # ── public ───────────────────────────────────────────────────────────────

    def update(self, freq: float, rms: float) -> Optional[NoteEvent]:
        """Process one audio frame. Returns a NoteEvent when a note ends."""
        ts = time.monotonic()
        midi_now = _freq_to_midi_int(freq) if freq > 0 else None

        if midi_now is not None:
            self._started = True

        return self._advance(midi_now, ts)

    @property
    def started(self) -> bool:
        return self._started

    @property
    def ref_index(self) -> int:
        return self._ref_idx

    @property
    def reference_notes(self) -> List[Note]:
        return self._ref_play

    @property
    def is_complete(self) -> bool:
        return self._ref_idx >= len(self._ref_play)

    def get_expected_note(self) -> Optional[Note]:
        if self._ref_idx < len(self._ref_play):
            return self._ref_play[self._ref_idx]
        return None

    def get_score(self) -> dict:
        return {
            'correct':   self._score_correct,
            'total':     self._score_total,
            'transient': self._score_transient,
            'pct':       (self._score_correct / self._score_total * 100
                          if self._score_total > 0 else 0.0),
        }

    def reset(self):
        self._ref_idx         = 0
        self._state           = _State.IDLE
        self._cur_midi        = None
        self._confirm_midi    = None
        self._started         = False
        self._pitch_buf.clear()
        self._events.clear()
        self._score_correct   = 0
        self._score_total     = 0
        self._score_transient = 0

    def flush(self) -> Optional[NoteEvent]:
        """Force-end any in-progress note (call when stopping)."""
        if self._state == _State.SUSTAINED and self._cur_midi is not None:
            ts = time.monotonic()
            return self._end_note(ts)
        return None

    # ── state machine ─────────────────────────────────────────────────────────

    def _advance(self, midi_now: Optional[int], ts: float) -> Optional[NoteEvent]:
        state = self._state

        if state == _State.IDLE:
            if midi_now is not None:
                self._state        = _State.CONFIRM
                self._confirm_midi = midi_now
                self._confirm_start = ts
                self._pitch_buf.clear()
                self._pitch_buf.append(midi_now)
            return None

        if state == _State.CONFIRM:
            if midi_now is None:
                self._state = _State.IDLE
                return None
            self._pitch_buf.append(midi_now)
            # stable = all recent readings within ±1 semitone
            if _is_stable(self._pitch_buf) and \
               (ts - self._confirm_start) * 1000 >= CONFIRM_MS:
                self._cur_midi     = _modal_midi(self._pitch_buf)
                self._note_start   = self._confirm_start
                self._state        = _State.SUSTAINED
            else:
                # drift — re-anchor on current pitch
                if abs(midi_now - self._confirm_midi) > 1:
                    self._confirm_midi  = midi_now
                    self._confirm_start = ts
                    self._pitch_buf.clear()
                    self._pitch_buf.append(midi_now)
            return None

        if state == _State.SUSTAINED:
            if midi_now is None:
                # start silence timer
                self._state         = _State.SILENCE
                self._silence_start = ts
                return None
            # same note?
            if abs(midi_now - self._cur_midi) <= 1:
                self._pitch_buf.append(midi_now)
                return None
            # note changed — end previous note, start confirming new one
            event = self._end_note(ts)
            self._state         = _State.CONFIRM
            self._confirm_midi  = midi_now
            self._confirm_start = ts
            self._pitch_buf.clear()
            self._pitch_buf.append(midi_now)
            return event

        if state == _State.SILENCE:
            if midi_now is not None:
                dur_silent = (ts - self._silence_start) * 1000
                if dur_silent < SILENCE_MS:
                    # brief gap — resume the same note
                    if abs(midi_now - self._cur_midi) <= 1:
                        self._state = _State.SUSTAINED
                        return None
                # long silence or different pitch — end old note
                event = self._end_note(ts)
                self._state         = _State.CONFIRM
                self._confirm_midi  = midi_now
                self._confirm_start = ts
                self._pitch_buf.clear()
                self._pitch_buf.append(midi_now)
                return event
            else:
                dur_silent = (ts - self._silence_start) * 1000
                if dur_silent >= SILENCE_MS:
                    event = self._end_note(ts)
                    self._state = _State.IDLE
                    return event
            return None

        return None

    def _end_note(self, ts: float) -> Optional[NoteEvent]:
        """Score and return the note that just ended."""
        midi    = self._cur_midi
        if midi is None:
            self._state = _State.IDLE
            return None

        dur_ms  = (ts - self._note_start) * 1000
        self._cur_midi = None
        self._state    = _State.IDLE

        if dur_ms < MIN_NOTE_MS:
            return None   # too short to matter at all

        ref = self.get_expected_note()
        ref_idx = self._ref_idx

        if ref is None:
            # Past end of piece
            return None

        cents = freq_to_cents_from(
            440.0 * (2.0 ** ((midi - 69) / 12.0)),
            ref.midi,
        )

        if abs(cents) <= ACCEPT_CENTS:
            verdict = Verdict.CORRECT
            self._score_correct += 1
            self._score_total   += 1
            self._ref_idx       += 1
        elif abs(cents) <= CLOSE_CENTS:
            verdict = Verdict.CLOSE
            self._score_correct += 1   # count as correct for encouragement
            self._score_total   += 1
            self._ref_idx       += 1
        else:
            # Wrong note — is it transient?
            if dur_ms < TRANSIENT_MS:
                verdict = Verdict.TRANSIENT
                self._score_transient += 1
                # Do NOT advance ref_idx
            else:
                verdict = Verdict.WRONG
                self._score_total += 1
                self._ref_idx += 1     # advance anyway to avoid getting stuck

        event = NoteEvent(
            midi_detected  = midi,
            name_detected  = midi_to_name(midi),
            freq_detected  = 440.0 * (2.0 ** ((midi - 69) / 12.0)),
            cents_error    = cents,
            duration_ms    = dur_ms,
            verdict        = verdict,
            ref_note       = ref,
            ref_index      = ref_idx,
        )
        self._events.append(event)
        return event


# ── helpers ───────────────────────────────────────────────────────────────────

def _freq_to_midi_int(freq: float) -> Optional[int]:
    if freq <= 0:
        return None
    midi_f = freq_to_midi_float(freq)
    midi_i = round(midi_f)
    # Sanity-check: within violin range
    if 43 <= midi_i <= 105:  # G2–A7
        return midi_i
    return None


def _is_stable(buf: Deque[int]) -> bool:
    if len(buf) < 3:
        return False
    base = buf[-1]
    return all(abs(v - base) <= 1 for v in buf)


def _modal_midi(buf: Deque[int]) -> int:
    """Return the most frequent MIDI value in the buffer."""
    from collections import Counter
    counts = Counter(buf)
    return counts.most_common(1)[0][0]
