"""
Violin Practice Assistant — main GUI window.

Layout (top to bottom):
  • Header bar   — piece title + controls
  • Info row     — "You're playing" | "Target note" | score panel
  • Pitch meter  — intonation needle (±100 ¢)
  • Note strip   — scrolling sequence of reference notes
  • Status bar   — volume, time, feedback message
"""

import os
import queue
import time
import tkinter as tk
import tkinter.ttk as ttk
import tkinter.messagebox as mb
import tkinter.filedialog as fd
import math
from typing import Optional, List

from .abc_parser  import parse_abc_file, Note, midi_to_name, midi_to_freq
from .pitch_detector  import AudioStream
from .note_analyzer   import NoteAnalyzer, NoteEvent, Verdict

# ── colour palette (GitHub-dark inspired) ────────────────────────────────────
BG        = '#0d1117'
PANEL     = '#161b22'
BORDER    = '#30363d'
FG        = '#e6edf3'
FG2       = '#8b949e'
ACCENT    = '#58a6ff'
GREEN     = '#3fb950'
YELLOW    = '#d29922'
RED       = '#f85149'
ORANGE    = '#e3b341'
PURPLE    = '#bc8cff'

FONT_TITLE   = ('Helvetica', 14, 'bold')
FONT_NOTE    = ('Helvetica', 52, 'bold')
FONT_NOTE_SM = ('Helvetica', 20, 'bold')
FONT_HZ      = ('Helvetica', 14)
FONT_LABEL   = ('Helvetica', 11)
FONT_SMALL   = ('Helvetica', 10)
FONT_STATUS  = ('Helvetica', 11)

UPDATE_MS = 40   # UI refresh interval


class ViolinPracticeApp(tk.Tk):

    def __init__(self):
        super().__init__()
        self.title("Violin Practice Assistant")
        self.configure(bg=BG)
        self.minsize(900, 660)
        self.resizable(True, True)

        # ── state ────────────────────────────────────────────────────────────
        self._audio: Optional[AudioStream] = None
        self._analyzer: Optional[NoteAnalyzer] = None
        self._data_q: queue.Queue = queue.Queue(maxsize=120)

        self._piece_title  = ""
        self._key_str      = ""
        self._ref_notes:  List[Note] = []
        self._filepath:   Optional[str] = None

        self._running      = False
        self._start_time   = 0.0
        self._last_event:  Optional[NoteEvent] = None
        self._last_freq    = 0.0
        self._last_rms     = 0.0

        # pitch history ring-buffer for canvas graph
        self._history_len  = 120
        self._freq_history = [0.0] * self._history_len
        self._history_ptr  = 0

        self._build_ui()
        self._scan_music_folder()
        self.after(UPDATE_MS, self._tick)

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        # ── header ───────────────────────────────────────────────────────────
        hdr = tk.Frame(self, bg=PANEL, pady=6)
        hdr.grid(row=0, column=0, sticky='ew', padx=0, pady=0)
        hdr.columnconfigure(1, weight=1)

        tk.Label(hdr, text="🎻", bg=PANEL, fg=FG, font=('Helvetica', 20)
                 ).grid(row=0, column=0, padx=(12, 6))

        self._title_var = tk.StringVar(value="Load a piece to begin")
        tk.Label(hdr, textvariable=self._title_var,
                 bg=PANEL, fg=FG, font=FONT_TITLE, anchor='w'
                 ).grid(row=0, column=1, sticky='ew', padx=4)

        # piece selector
        ctrl = tk.Frame(hdr, bg=PANEL)
        ctrl.grid(row=0, column=2, padx=12)

        self._piece_var = tk.StringVar()
        self._piece_menu = ttk.Combobox(
            ctrl, textvariable=self._piece_var,
            state='readonly', width=26, font=FONT_SMALL)
        self._piece_menu.grid(row=0, column=0, padx=(0, 6))
        self._piece_menu.bind('<<ComboboxSelected>>', self._on_piece_selected)

        ttk.Button(ctrl, text="Browse…",
                   command=self._browse_file
                   ).grid(row=0, column=1, padx=(0, 8))

        self._start_btn = ttk.Button(
            ctrl, text="▶  Start Practice", command=self._toggle_practice)
        self._start_btn.grid(row=0, column=2)

        _sep(self, row=1)

        # ── info row: You | Target | Score ───────────────────────────────────
        info = tk.Frame(self, bg=BG)
        info.grid(row=2, column=0, sticky='ew', padx=12, pady=8)
        info.columnconfigure(0, weight=2)
        info.columnconfigure(1, weight=2)
        info.columnconfigure(2, weight=1)

        # "You are playing"
        you_f = _panel(info, col=0)
        tk.Label(you_f, text="YOU ARE PLAYING",
                 bg=PANEL, fg=FG2, font=FONT_SMALL).pack(pady=(8, 0))
        self._you_note_var = tk.StringVar(value="—")
        tk.Label(you_f, textvariable=self._you_note_var,
                 bg=PANEL, fg=FG, font=FONT_NOTE).pack()
        self._you_hz_var = tk.StringVar(value="")
        tk.Label(you_f, textvariable=self._you_hz_var,
                 bg=PANEL, fg=FG2, font=FONT_HZ).pack(pady=(0, 8))

        # "Target"
        tgt_f = _panel(info, col=1)
        tk.Label(tgt_f, text="TARGET NOTE",
                 bg=PANEL, fg=FG2, font=FONT_SMALL).pack(pady=(8, 0))
        self._tgt_note_var = tk.StringVar(value="—")
        self._tgt_lbl = tk.Label(tgt_f, textvariable=self._tgt_note_var,
                                 bg=PANEL, fg=ACCENT, font=FONT_NOTE)
        self._tgt_lbl.pack()
        self._verdict_var = tk.StringVar(value="")
        self._verdict_lbl = tk.Label(tgt_f, textvariable=self._verdict_var,
                                     bg=PANEL, fg=GREEN, font=FONT_NOTE_SM)
        self._verdict_lbl.pack(pady=(0, 8))

        # Score panel
        scr_f = _panel(info, col=2)
        tk.Label(scr_f, text="SCORE",
                 bg=PANEL, fg=FG2, font=FONT_SMALL).pack(pady=(8, 0))
        self._score_var = tk.StringVar(value="—")
        tk.Label(scr_f, textvariable=self._score_var,
                 bg=PANEL, fg=GREEN, font=('Helvetica', 36, 'bold')).pack()
        self._notes_var = tk.StringVar(value="")
        tk.Label(scr_f, textvariable=self._notes_var,
                 bg=PANEL, fg=FG2, font=FONT_SMALL).pack()
        self._time_var = tk.StringVar(value="0:00")
        tk.Label(scr_f, textvariable=self._time_var,
                 bg=PANEL, fg=FG2, font=FONT_SMALL).pack(pady=(0, 8))

        # ── pitch meter ───────────────────────────────────────────────────────
        meter_outer = tk.Frame(self, bg=BG)
        meter_outer.grid(row=3, column=0, sticky='nsew', padx=12, pady=(0, 4))
        meter_outer.columnconfigure(0, weight=1)
        meter_outer.rowconfigure(1, weight=1)

        tk.Label(meter_outer, text="INTONATION",
                 bg=BG, fg=FG2, font=FONT_SMALL, anchor='w'
                 ).grid(row=0, column=0, sticky='w')

        self._meter_canvas = tk.Canvas(
            meter_outer, height=50, bg=PANEL, highlightthickness=1,
            highlightbackground=BORDER)
        self._meter_canvas.grid(row=1, column=0, sticky='ew')
        self._meter_canvas.bind('<Configure>', lambda *_: self._draw_meter())

        self._cents_var = tk.StringVar(value="")
        tk.Label(meter_outer, textvariable=self._cents_var,
                 bg=BG, fg=FG2, font=FONT_SMALL).grid(row=2, column=0)

        # ── note strip ────────────────────────────────────────────────────────
        strip_outer = tk.Frame(self, bg=BG)
        strip_outer.grid(row=4, column=0, sticky='ew', padx=12, pady=(4, 0))
        strip_outer.columnconfigure(0, weight=1)

        tk.Label(strip_outer, text="NOTE SEQUENCE",
                 bg=BG, fg=FG2, font=FONT_SMALL, anchor='w'
                 ).grid(row=0, column=0, sticky='w')

        self._strip_canvas = tk.Canvas(
            strip_outer, height=90, bg=PANEL, highlightthickness=1,
            highlightbackground=BORDER)
        self._strip_canvas.grid(row=1, column=0, sticky='ew')
        self._strip_canvas.bind('<Configure>', lambda *_: self._draw_strip())

        # ── history graph ─────────────────────────────────────────────────────
        graph_outer = tk.Frame(self, bg=BG)
        graph_outer.grid(row=5, column=0, sticky='ew', padx=12, pady=(4, 0))
        graph_outer.columnconfigure(0, weight=1)

        tk.Label(graph_outer, text="PITCH HISTORY",
                 bg=BG, fg=FG2, font=FONT_SMALL, anchor='w'
                 ).grid(row=0, column=0, sticky='w')

        self._graph_canvas = tk.Canvas(
            graph_outer, height=80, bg=PANEL, highlightthickness=1,
            highlightbackground=BORDER)
        self._graph_canvas.grid(row=1, column=0, sticky='ew')

        # ── status bar ────────────────────────────────────────────────────────
        status_f = tk.Frame(self, bg=PANEL, pady=6)
        status_f.grid(row=6, column=0, sticky='ew', padx=0, pady=(8, 0))
        status_f.columnconfigure(1, weight=1)

        self._vol_canvas = tk.Canvas(
            status_f, width=120, height=14, bg=PANEL, highlightthickness=0)
        self._vol_canvas.grid(row=0, column=0, padx=12)

        self._status_var = tk.StringVar(value="Load a piece and press Start Practice.")
        tk.Label(status_f, textvariable=self._status_var,
                 bg=PANEL, fg=FG2, font=FONT_STATUS, anchor='w'
                 ).grid(row=0, column=1, sticky='w')

        # style
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('TButton',
                         background=ACCENT, foreground='#0d1117',
                         font=FONT_LABEL, padding=(10, 4))
        style.map('TButton', background=[('active', '#79c0ff')])
        style.configure('TCombobox',
                         fieldbackground=PANEL, background=PANEL,
                         foreground=FG, selectbackground=ACCENT,
                         selectforeground='#0d1117')

    # ── piece management ──────────────────────────────────────────────────────

    def _scan_music_folder(self):
        music_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'music')
        abc_files = []
        if os.path.isdir(music_dir):
            for fn in sorted(os.listdir(music_dir)):
                if fn.lower().endswith('.abc'):
                    abc_files.append(os.path.join(music_dir, fn))
        self._abc_paths = abc_files
        display = [os.path.basename(p) for p in abc_files]
        self._piece_menu['values'] = display
        if display:
            self._piece_menu.current(0)
            self._load_piece(abc_files[0])

    def _on_piece_selected(self, _event=None):
        idx = self._piece_menu.current()
        if 0 <= idx < len(self._abc_paths):
            self._load_piece(self._abc_paths[idx])

    def _browse_file(self):
        path = fd.askopenfilename(
            title="Open ABC file",
            filetypes=[("ABC notation", "*.abc"), ("All files", "*.*")])
        if path:
            self._load_piece(path)

    def _load_piece(self, filepath: str):
        try:
            title, key, _, notes = parse_abc_file(filepath)
        except Exception as e:
            mb.showerror("Parse error", f"Could not read {filepath}:\n{e}")
            return
        self._filepath    = filepath
        self._piece_title = title
        self._key_str     = key
        self._ref_notes   = notes
        self._title_var.set(f"{title}  •  Key: {key}")
        self._status_var.set(
            f"Loaded: {title}  —  {len([n for n in notes if not n.is_rest])} notes  "
            f"({os.path.basename(filepath)})")
        self._analyzer = NoteAnalyzer(notes)
        self._draw_strip()

    # ── practice control ──────────────────────────────────────────────────────

    def _toggle_practice(self):
        if self._running:
            self._stop_practice()
        else:
            self._start_practice()

    def _start_practice(self):
        if not self._ref_notes:
            mb.showwarning("No piece", "Please load an ABC piece first.")
            return
        if self._analyzer is None:
            self._analyzer = NoteAnalyzer(self._ref_notes)
        else:
            self._analyzer.reset()

        self._score_var.set("0%")
        self._notes_var.set("0 / 0")
        self._verdict_var.set("")
        self._freq_history = [0.0] * self._history_len

        try:
            self._audio = AudioStream(on_frame=self._on_audio_frame)
            self._audio.start()
        except Exception as e:
            mb.showerror("Audio error",
                         f"Cannot open microphone:\n{e}\n\n"
                         "On Linux, ensure 'libportaudio2' is installed:\n"
                         "  sudo apt-get install libportaudio2")
            return

        self._running    = True
        self._start_time = time.monotonic()
        self._start_btn.configure(text="■  Stop")
        self._status_var.set("Listening… pick up your bow and play!")

    def _stop_practice(self):
        self._running = False
        if self._audio:
            self._audio.stop()
            self._audio = None
        if self._analyzer:
            evt = self._analyzer.flush()
            if evt:
                self._process_event(evt)
        self._start_btn.configure(text="▶  Start Practice")
        score = self._analyzer.get_score() if self._analyzer else {}
        pct   = score.get('pct', 0)
        self._status_var.set(
            f"Session ended — Final score: {pct:.0f}%  {_encourage(pct)}")

    # ── audio callback (background thread) ───────────────────────────────────

    def _on_audio_frame(self, freq: float, rms: float):
        try:
            self._data_q.put_nowait((freq, rms))
        except queue.Full:
            pass  # drop oldest; UI is just slow to catch up

    # ── main UI tick (main thread) ────────────────────────────────────────────

    def _tick(self):
        if self._running:
            processed = 0
            while processed < 8:  # batch up to 8 frames per tick
                try:
                    freq, rms = self._data_q.get_nowait()
                except queue.Empty:
                    break
                self._last_freq = freq
                self._last_rms  = rms
                self._freq_history[self._history_ptr] = freq
                self._history_ptr = (self._history_ptr + 1) % self._history_len

                if self._analyzer:
                    evt = self._analyzer.update(freq, rms)
                    if evt:
                        self._process_event(evt)
                processed += 1

            self._refresh_display()

        self.after(UPDATE_MS, self._tick)

    def _process_event(self, evt: NoteEvent):
        self._last_event = evt

    # ── display refresh ───────────────────────────────────────────────────────

    def _refresh_display(self):
        freq = self._last_freq
        rms  = self._last_rms
        ana  = self._analyzer

        # ── YOU panel ────────────────────────────────────────────────────────
        if freq > 0:
            from .abc_parser import freq_to_midi_float
            midi_f = freq_to_midi_float(freq)
            midi_i = round(midi_f)
            name   = midi_to_name(midi_i)
            self._you_note_var.set(name)
            self._you_hz_var.set(f"{freq:.1f} Hz")
        elif ana and ana.started:
            self._you_note_var.set("—")
            self._you_hz_var.set("")
        else:
            self._you_note_var.set("—")
            self._you_hz_var.set("waiting for sound…")

        # ── TARGET panel ─────────────────────────────────────────────────────
        expected = ana.get_expected_note() if ana else None
        if expected:
            self._tgt_note_var.set(expected.name)
            self._tgt_lbl.configure(fg=ACCENT)
        else:
            self._tgt_note_var.set("—")

        # ── verdict from last event ──────────────────────────────────────────
        evt = self._last_event
        if evt:
            if evt.verdict == Verdict.CORRECT:
                self._verdict_var.set("✓  Correct!")
                self._verdict_lbl.configure(fg=GREEN)
            elif evt.verdict == Verdict.CLOSE:
                cents = evt.cents_error
                dir_s = "sharp ▲" if cents > 0 else "flat ▼"
                self._verdict_var.set(f"~ Adjust intonation ({dir_s})")
                self._verdict_lbl.configure(fg=YELLOW)
            elif evt.verdict == Verdict.WRONG:
                self._verdict_var.set(f"✗  Expected {evt.ref_note.name}")
                self._verdict_lbl.configure(fg=RED)
            elif evt.verdict == Verdict.TRANSIENT:
                pass  # don't show transient mistakes — be encouraging

        # ── score ────────────────────────────────────────────────────────────
        if ana:
            s = ana.get_score()
            self._score_var.set(f"{s['pct']:.0f}%")
            self._notes_var.set(f"{s['correct']} / {s['total']} notes")
            elapsed = time.monotonic() - self._start_time
            m, sec = divmod(int(elapsed), 60)
            self._time_var.set(f"{m}:{sec:02d}")

        # ── status message ────────────────────────────────────────────────────
        if ana and ana.is_complete:
            s = ana.get_score()
            self._status_var.set(
                f"🎉  Piece complete! Score: {s['pct']:.0f}%  {_encourage(s['pct'])}")
            self._stop_practice()
        elif freq > 0:
            self._status_var.set("🎵  Listening…")
        elif ana and ana.started:
            self._status_var.set("Paused… continue playing when ready.")

        # ── volume bar ────────────────────────────────────────────────────────
        self._draw_volume(rms)

        # ── pitch meter ───────────────────────────────────────────────────────
        self._draw_meter()

        # ── note strip ────────────────────────────────────────────────────────
        self._draw_strip()

        # ── pitch history graph ───────────────────────────────────────────────
        self._draw_graph()

    # ── canvas drawing ────────────────────────────────────────────────────────

    def _draw_volume(self, rms: float):
        c = self._vol_canvas
        w, h = 120, 14
        c.delete('all')
        c.create_rectangle(0, 0, w, h, fill=BORDER, outline='')
        bar_w = int(min(rms / 0.3, 1.0) * w)
        if bar_w > 0:
            colour = GREEN if rms < 0.15 else (YELLOW if rms < 0.25 else RED)
            c.create_rectangle(0, 0, bar_w, h, fill=colour, outline='')
        c.create_text(w // 2, h // 2, text="VOL", fill=FG2, font=('Helvetica', 8))

    def _draw_meter(self):
        c   = self._meter_canvas
        w   = c.winfo_width()
        h   = c.winfo_height()
        if w < 10:
            return
        c.delete('all')

        # background
        c.create_rectangle(0, 0, w, h, fill=PANEL, outline='')

        # coloured zones: ±25¢ green, ±75¢ yellow, beyond red
        cx = w // 2
        scale = w / 200.0   # pixels per cent

        for colour, zone_range in [('#2d1b00', 75), ('#0f2d0f', 25)]:
            zw = int(zone_range * scale)
            c.create_rectangle(cx - zw, 8, cx + zw, h - 8,
                               fill=colour, outline='')

        # centre line (target)
        c.create_line(cx, 4, cx, h - 4, fill=ACCENT, width=2)

        # tick marks
        for cents_tick in range(-100, 101, 25):
            x = int(cx + cents_tick * scale)
            c.create_line(x, h // 2 - 4, x, h // 2 + 4, fill=BORDER, width=1)
            if cents_tick in (-100, -50, 0, 50, 100):
                label = f"{cents_tick:+d}¢" if cents_tick != 0 else "in tune"
                c.create_text(x, h - 4, text=label, fill=FG2,
                              font=('Helvetica', 8), anchor='s')

        # needle
        freq     = self._last_freq
        expected = self._analyzer.get_expected_note() if self._analyzer else None
        if freq > 0 and expected:
            from .abc_parser import freq_to_cents_from
            cents = freq_to_cents_from(freq, expected.midi)
            self._cents_var.set(f"{cents:+.0f}¢  ({_intonation_label(cents)})")
            cents_clamped = max(-100, min(100, cents))
            nx = int(cx + cents_clamped * scale)
            colour = (GREEN if abs(cents) <= 25
                      else YELLOW if abs(cents) <= 75 else RED)
            c.create_line(nx, 2, nx, h - 2, fill=colour, width=5)
        else:
            self._cents_var.set("")

    def _draw_strip(self):
        c = self._strip_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 10 or not self._ref_notes:
            return

        ana       = self._analyzer
        ref_play  = [n for n in self._ref_notes if not n.is_rest]
        cur_idx   = ana.ref_index if ana else 0

        c.delete('all')
        c.create_rectangle(0, 0, w, h, fill=PANEL, outline='')

        n_visible = 11
        cell_w    = w / n_visible
        cy        = h // 2
        r_norm    = 18
        r_cur     = 26

        # which notes to show: cur_idx centred at position 5 (0-indexed)
        start_idx = cur_idx - (n_visible // 2)

        for slot in range(n_visible):
            note_i = start_idx + slot
            cx_pos = int((slot + 0.5) * cell_w)
            is_cur = (note_i == cur_idx)

            if note_i < 0 or note_i >= len(ref_play):
                # empty slot
                c.create_oval(cx_pos - 6, cy - 6, cx_pos + 6, cy + 6,
                              fill=BORDER, outline='')
                continue

            note = ref_play[note_i]
            r    = r_cur if is_cur else r_norm

            if note_i < cur_idx:
                # already played
                if self._last_event and self._last_event.ref_index == note_i:
                    ev = self._last_event
                    fill = (GREEN if ev.verdict in (Verdict.CORRECT, Verdict.CLOSE)
                            else RED)
                else:
                    fill = '#2a3a2a' if True else BORDER
                    fill = BORDER
                outline = ''
                text_c  = FG2
            elif is_cur:
                fill    = ACCENT
                outline = FG
                text_c  = '#0d1117'
            else:
                fill    = PANEL
                outline = BORDER
                text_c  = FG2

            c.create_oval(cx_pos - r, cy - r, cx_pos + r, cy + r,
                          fill=fill, outline=outline, width=2 if is_cur else 0)
            # note name (shorten to base+octave, drop '#' for readability on small circles)
            label = note.name[:2] if len(note.name) > 2 else note.name
            c.create_text(cx_pos, cy, text=label, fill=text_c,
                          font=('Helvetica', 11 if is_cur else 9, 'bold'))
            # duration dot below circle for long notes
            if note.duration >= 1.5:
                for dot_i in range(min(int(note.duration // 1.0), 4)):
                    dx = cx_pos - 4 + dot_i * 6
                    dy = cy + r + 6
                    c.create_oval(dx - 2, dy - 2, dx + 2, dy + 2,
                                  fill=text_c, outline='')

    def _draw_graph(self):
        c = self._graph_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 10:
            return
        c.delete('all')
        c.create_rectangle(0, 0, w, h, fill=PANEL, outline='')

        # expected frequency reference line
        expected = self._analyzer.get_expected_note() if self._analyzer else None
        if expected:
            ref_freq = expected.freq
            ref_midi = expected.midi
            # draw ±1 semitone band
            f_hi = midi_to_freq(ref_midi + 1)
            f_lo = midi_to_freq(ref_midi - 1)
            y_ref = _freq_to_y(ref_freq, h)
            y_hi  = _freq_to_y(f_hi, h)
            y_lo  = _freq_to_y(f_lo, h)
            c.create_rectangle(0, y_hi, w, y_lo,
                               fill='#0f2a0f', outline='')
            c.create_line(0, y_ref, w, y_ref,
                          fill=ACCENT, width=1, dash=(4, 4))

        # pitch trace
        buf = (self._freq_history[self._history_ptr:] +
               self._freq_history[:self._history_ptr])
        pts = []
        for i, f in enumerate(buf):
            if f > 0:
                x = int(i * w / self._history_len)
                y = _freq_to_y(f, h)
                pts.append((x, y))
            else:
                if len(pts) >= 2:
                    flat = [v for p in pts for v in p]
                    c.create_line(*flat, fill=GREEN, width=2, smooth=True)
                pts = []
        if len(pts) >= 2:
            flat = [v for p in pts for v in p]
            c.create_line(*flat, fill=GREEN, width=2, smooth=True)

    # ── window close ──────────────────────────────────────────────────────────

    def destroy(self):
        self._running = False
        if self._audio:
            self._audio.stop()
        super().destroy()


# ── layout helpers ─────────────────────────────────────────────────────────────

def _sep(root, row: int):
    tk.Frame(root, bg=BORDER, height=1).grid(row=row, column=0, sticky='ew')


def _panel(parent, col: int) -> tk.Frame:
    f = tk.Frame(parent, bg=PANEL, relief='flat',
                 highlightthickness=1, highlightbackground=BORDER)
    f.grid(row=0, column=col, sticky='nsew', padx=4, pady=2)
    return f


def _freq_to_y(freq: float, h: int) -> int:
    """Map frequency to canvas Y coordinate (log scale, 150–1400 Hz)."""
    lo, hi = math.log2(150), math.log2(1400)
    if freq <= 0:
        return h
    lf = math.log2(max(150, min(1400, freq)))
    return int(h - (lf - lo) / (hi - lo) * h)


def _intonation_label(cents: float) -> str:
    a = abs(cents)
    if a <= 10:
        return "excellent"
    if a <= 25:
        return "in tune"
    if a <= 50:
        return "sharp" if cents > 0 else "flat"
    if a <= 75:
        return "quite sharp" if cents > 0 else "quite flat"
    return "very sharp" if cents > 0 else "very flat"


def _encourage(pct: float) -> str:
    if pct >= 90: return "🌟 Excellent!"
    if pct >= 75: return "👍 Very good!"
    if pct >= 60: return "😊 Good job!"
    if pct >= 40: return "💪 Keep practising!"
    return "🎯 Try again — you can do it!"
