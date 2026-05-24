"""
ABC notation parser.

Converts an ABC file into a flat list of Note objects (pitch + duration).
Handles key signatures (including modal keys), accidentals, dotted rhythms,
ties, chords (first note kept), grace notes (skipped), and simple repeats.

Octave convention (matching standard abc2midi behaviour):
  Uppercase C–B  = C4–B4  (MIDI 60–71)
  Lowercase c–b  = C5–B5  (MIDI 72–83)
  Each trailing ','  lowers by one octave (-12)
  Each trailing "'"  raises by one octave (+12)
"""

import re
import math
from dataclasses import dataclass, field
from typing import List, Tuple, Dict, Optional

# ── semitone offsets within an octave ───────────────────────────────────────
_SEMI = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}

# Sharp/flat order on the circle of fifths
_SHARP_ORDER = ['F', 'C', 'G', 'D', 'A', 'E', 'B']
_FLAT_ORDER  = ['B', 'E', 'A', 'D', 'G', 'C', 'F']

# Mode → semitones to ADD to root to reach the parent major key tonic (mod 12).
# Formula: parent_semi = (root_semi + _MODE_BACK[mode]) % 12
# Derivation: mode degree n means root is the n-th note of its parent major scale,
#             so parent = root - (n-1) semitones = root + (12-(n-1)) mod 12.
#   Ionian/major (1st): +0    Dorian (2nd): +10   Phrygian (3rd): +8
#   Lydian (4th): +7          Mixolydian (5th): +5 Aeolian/minor (6th): +3
#   Locrian (7th): +1
_MODE_BACK = {
    '': 0, 'maj': 0, 'major': 0, 'ion': 0, 'ionian': 0,
    'm': 3, 'min': 3, 'minor': 3, 'aeo': 3, 'aeolian': 3,
    'dor': 10, 'dorian': 10,
    'phr': 8, 'phrygian': 8,
    'lyd': 7, 'lydian': 7,
    'mix': 5, 'mixolydian': 5,
    'loc': 1, 'locrian': 1,
}

# Note names for MIDI display
_NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

# Circle-of-fifths major tonic (semitone) → number of sharps (+) or flats (-)
_TONIC_TO_SHARPS: Dict[int, int] = {
    0: 0,   # C
    7: 1,   # G
    2: 2,   # D
    9: 3,   # A
    4: 4,   # E
    11: 5,  # B
    6: 6,   # F# / Gb  (ambiguous, treated as sharps)
    5: -1,  # F
    10: -2, # Bb
    3: -3,  # Eb
    8: -4,  # Ab
    1: -5,  # Db
    # Cb (all flats) = 0 semitone → same as C: handled by fallback
}


@dataclass
class Note:
    midi: int
    duration: float   # quarter-note beats
    is_rest: bool = False
    name: str = field(default='', compare=False)

    def __post_init__(self):
        if not self.name:
            self.name = 'rest' if self.is_rest else midi_to_name(self.midi)

    @property
    def freq(self) -> float:
        return midi_to_freq(self.midi) if not self.is_rest else 0.0


# ── helpers ─────────────────────────────────────────────────────────────────

def midi_to_name(midi: int) -> str:
    octave = (midi // 12) - 1
    return f"{_NOTE_NAMES[midi % 12]}{octave}"


def midi_to_freq(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def freq_to_midi_float(freq: float) -> float:
    """Frequency → continuous MIDI note number (unrounded)."""
    if freq <= 0:
        return 0.0
    return 69.0 + 12.0 * math.log2(freq / 440.0)


def freq_to_cents_from(freq: float, target_midi: int) -> float:
    """Cents deviation of freq from target MIDI note (+= sharp, -= flat)."""
    if freq <= 0:
        return 0.0
    return 1200.0 * math.log2(freq / midi_to_freq(target_midi))


def _key_accidentals(key_str: str) -> Dict[str, int]:
    """
    Parse an ABC K: value (e.g. "D", "Edor", "Bb", "F#m") and return a
    dict mapping note letter → semitone offset (+1 sharp, -1 flat).
    """
    key_str = key_str.strip()
    if not key_str:
        return {}

    root_letter = key_str[0].upper()
    if root_letter not in _SEMI:
        return {}

    idx = 1
    root_acc = 0
    if idx < len(key_str) and key_str[idx] in '#b':
        root_acc = 1 if key_str[idx] == '#' else -1
        idx += 1

    mode_str = key_str[idx:].lower().strip()

    root_semi = (_SEMI[root_letter] + root_acc) % 12
    back = _MODE_BACK.get(mode_str, 0)
    parent_semi = (root_semi + back) % 12

    n_sharps = _TONIC_TO_SHARPS.get(parent_semi, 0)

    accs: Dict[str, int] = {}
    if n_sharps > 0:
        for note in _SHARP_ORDER[:n_sharps]:
            accs[note] = 1
    elif n_sharps < 0:
        for note in _FLAT_ORDER[:(-n_sharps)]:
            accs[note] = -1
    return accs


# ── public API ───────────────────────────────────────────────────────────────

def parse_abc_file(filepath: str) -> Tuple[str, str, float, List[Note]]:
    with open(filepath, 'r', encoding='utf-8', errors='replace') as fh:
        content = fh.read()
    return parse_abc(content)


def parse_abc(content: str) -> Tuple[str, str, float, List[Note]]:
    """
    Returns (title, key_str, tempo_bpm, notes).
    Notes include rests; filter with `n.is_rest` when needed.
    """
    title = "Unknown Piece"
    key_str = "C"
    default_beats = 0.5   # L:1/8 → 0.5 quarter-note beats
    tempo = 120.0
    body_lines: List[str] = []
    in_body = False

    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith('%'):
            continue
        if line.startswith('T:') and not in_body:
            title = line[2:].strip()
        elif line.startswith('M:'):
            # ABC convention: default L is 1/8 if meter < 0.75, else 1/16
            sig = line[2:].strip().replace('C|', '4/4').replace('C', '4/4')
            if '/' in sig:
                try:
                    num, den = sig.split('/', 1)
                    default_beats = 0.5 if (int(num)/int(den)) < 0.75 else 0.25
                except ValueError:
                    pass
        elif line.startswith('L:'):
            frac = line[2:].strip()
            if '/' in frac:
                try:
                    n, d = frac.split('/', 1)
                    default_beats = 4.0 * int(n) / int(d)
                except ValueError:
                    pass
        elif line.startswith('Q:'):
            q = line[2:].strip()
            try:
                if '=' in q:
                    _, bpm = q.rsplit('=', 1)
                    tempo = float(bpm)
                else:
                    # Could be like "3/8=120" with no note value prefix
                    tempo = float(re.search(r'[\d.]+$', q).group())
            except (AttributeError, ValueError):
                pass
        elif line.startswith('K:'):
            key_str = line[2:].strip()
            in_body = True
        elif in_body:
            body_lines.append(line)

    key_accs = _key_accidentals(key_str)
    notes = _parse_body('\n'.join(body_lines), key_accs, default_beats)
    return title, key_str, tempo, notes


# ── body parser ──────────────────────────────────────────────────────────────

def _parse_body(body: str, key_accs: Dict[str, int], default_beats: float) -> List[Note]:
    notes: List[Note] = []
    # strip inline comments and inline header fields
    body = re.sub(r'%[^\n]*', '', body)
    body = re.sub(r'\[[A-Za-z]:[^\]]*\]', '', body)

    i = 0
    n = len(body)
    bar_accs: Dict[str, int] = {}   # accidentals active in the current bar
    repeat_start: Optional[int] = None  # index into notes[] where |: was found

    while i < n:
        c = body[i]

        # ── whitespace ──────────────────────────────────────────────────────
        if c in ' \t\n\r':
            i += 1
            continue

        # ── bar lines ───────────────────────────────────────────────────────
        if c == '|':
            bar_accs = {}
            i += 1
            if i < n:
                if body[i] == ':':          # |: repeat start
                    repeat_start = len(notes)
                    i += 1
                elif body[i] == '|':        # || double bar
                    i += 1
                elif body[i] == ']':        # |] final bar
                    i += 1
            continue

        if c == ':' and i + 1 < n and body[i + 1] == '|':
            # :| repeat end – duplicate from repeat_start
            bar_accs = {}
            i += 2
            if repeat_start is not None:
                notes.extend(notes[repeat_start:])
                repeat_start = None
            # skip optional space then check for [2 alternate ending
            continue

        # ── rest ────────────────────────────────────────────────────────────
        if c in 'zZxX':
            i += 1
            mult, consumed = _parse_length(body, i)
            i += consumed
            notes.append(Note(midi=0, duration=default_beats * mult, is_rest=True))
            continue

        # ── chord [CEG] ─ keep first non-rest note ──────────────────────────
        if c == '[':
            # Could also be [1 / [2 volta brackets
            if i + 1 < n and body[i + 1].isdigit():
                i += 2  # skip [1 or [2
                continue
            end = body.find(']', i + 1)
            if end == -1:
                i += 1
                continue
            chord_content = body[i + 1:end]
            i = end + 1
            outer_mult, consumed = _parse_length(body, i)
            i += consumed
            sub = _parse_body(chord_content + '|', key_accs.copy(), default_beats)
            if sub:
                sub[0].duration = default_beats * outer_mult
                notes.append(sub[0])
            continue

        # ── grace notes {c2d} ── skip entirely ──────────────────────────────
        if c == '{':
            end = body.find('}', i)
            i = (end + 1) if end != -1 else i + 1
            continue

        # ── decorations !pp! +mf+ ── skip ───────────────────────────────────
        if c == '!':
            end = body.find('!', i + 1)
            i = (end + 1) if end != -1 else i + 1
            continue
        if c == '+':
            end = body.find('+', i + 1)
            i = (end + 1) if end != -1 else i + 1
            continue

        # ── accidental prefix ────────────────────────────────────────────────
        explicit_acc: Optional[int] = None
        if c in '^_=':
            count_sharp = 0
            count_flat = 0
            natural = False
            while i < n and body[i] in '^_=':
                if body[i] == '^':
                    count_sharp += 1
                elif body[i] == '_':
                    count_flat += 1
                else:
                    natural = True
                i += 1
            if natural and count_sharp == 0 and count_flat == 0:
                explicit_acc = 0   # natural sign
            else:
                explicit_acc = count_sharp - count_flat
            c = body[i] if i < n else ''

        # ── note ─────────────────────────────────────────────────────────────
        if c in 'CDEFGABcdefgab':
            letter = c.upper()
            is_lower = c.islower()
            i += 1

            # base MIDI: uppercase → octave 4, lowercase → octave 5
            # MIDI = 12*(octave+1) + semitone  →  C4=60, A4=69, c=C5=72
            base_midi = 12 * (6 if is_lower else 5) + _SEMI[letter]

            # octave modifiers
            while i < n and body[i] == "'":
                base_midi += 12
                i += 1
            while i < n and body[i] == ',':
                base_midi -= 12
                i += 1

            # resolve accidental: explicit > bar-memory > key signature
            if explicit_acc is not None:
                acc = explicit_acc
                bar_accs[letter] = acc
            elif letter in bar_accs:
                acc = bar_accs[letter]
            else:
                acc = key_accs.get(letter, 0)

            midi = base_midi + acc

            # duration
            mult, consumed = _parse_length(body, i)
            i += consumed

            # dots: each '.' adds half current length
            dot_mult = 1.0
            dot_val = 0.5
            while i < n and body[i] == '.':
                dot_mult += dot_val
                dot_val /= 2
                i += 1

            # tie marker – we don't merge tied notes but skip the '-'
            if i < n and body[i] == '-':
                i += 1

            notes.append(Note(
                midi=midi,
                duration=default_beats * mult * dot_mult,
            ))
            continue

        # ── skip anything else (slur brackets, ornament chars, etc.) ─────────
        i += 1

    return notes


def _parse_length(body: str, i: int) -> Tuple[float, int]:
    """
    Parse an optional ABC length suffix starting at body[i].
    Returns (multiplier, chars_consumed).

    Formats: (none)→1  2→2  /→0.5  /2→0.5  3/2→1.5  3/→1.5
    Repeated slashes like // = ×0.25 are handled.
    """
    n = len(body)
    start = i
    num_s = ''
    den_s = ''

    while i < n and body[i].isdigit():
        num_s += body[i]
        i += 1

    if i >= n or body[i] != '/':
        return (float(num_s) if num_s else 1.0), (i - start)

    # count consecutive slashes (each halves the value)
    slash_count = 0
    while i < n and body[i] == '/':
        slash_count += 1
        i += 1

    while i < n and body[i].isdigit():
        den_s += body[i]
        i += 1

    num = int(num_s) if num_s else 1
    if den_s:
        den = int(den_s)
    else:
        den = 2 ** slash_count

    return num / den, (i - start)
