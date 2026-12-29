import configparser
import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk
import urllib.request
import webbrowser
import miniaudio

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CFG_PATH = os.path.join(APP_DIR, "autoradio_config.ini")
BASE_HOST = "https://freeverse.cc"

CHANNELS = [
    ("pop-rock-folk", "Pop-Rock-Folk", BASE_HOST + "/stream/pop-rock-folk"),
    ("soul-jazz-rnb", "Soul-Jazz-RnB", BASE_HOST + "/stream/soul-jazz-rnb"),
    ("chronicles",    "Chronicles",    BASE_HOST + "/stream/chronicles"),
]
LABEL_TO_KEY = {lbl: key for key, lbl, _ in CHANNELS}
KEY_TO_LABEL = {key: lbl for key, lbl, _ in CHANNELS}
KEY_TO_URL = {key: url for key, _, url in CHANNELS}
META_URL = BASE_HOST + "/nowplaying.php"


class HttpsAudioSource(miniaudio.StreamableSource):
    def __init__(self, url: str):
        super().__init__()
        req = urllib.request.Request(url, headers={"User-Agent": "FreeVerse-Autoradio/1.1"})
        self.resp = urllib.request.urlopen(req, timeout=8)

    def read(self, num_bytes: int) -> bytes:
        return self.resp.read(num_bytes)

    def close(self):
        try:
            self.resp.close()
        except Exception:
            pass


class CockpitAutoradio:
    def __init__(self):
        self.cfg = configparser.ConfigParser()
        self.cfg.read(CFG_PATH, encoding="utf-8-sig")

        self.bg = self.cfg.get("HUD_THEME", "bg_color", fallback="#070D19")
        self.border = self.cfg.get("HUD_THEME", "border_color", fallback="#38BDF8")
        self.accent = self.cfg.get("HUD_THEME", "accent_color", fallback="#0EA5E9")
        self.btn_bg = self.cfg.get("HUD_THEME", "button_bg", fallback="#132038")
        self.fg = self.cfg.get("HUD_THEME", "text_color", fallback="#F8FAFC")
        self.muted = self.cfg.get("HUD_THEME", "muted_color", fallback="#94A3B8")
        self.cc_col = self.cfg.get("HUD_THEME", "cc_badge_color", fallback="#34D399")
        self.alpha = max(0.35, min(1.0, self.cfg.getfloat("HUD_THEME", "opacity", fallback=0.92)))

        self.win_h = max(24, self.cfg.getint("WINDOW", "height", fallback=28))
        self.win_w = max(420, self.cfg.getint("WINDOW", "width", fallback=520))
        self.pos_x = self.cfg.getint("WINDOW", "pos_x", fallback=120)
        self.pos_y = self.cfg.getint("WINDOW", "pos_y", fallback=6)
        self.topmost = self.cfg.getboolean("WINDOW", "always_on_top", fallback=True)

        self.cur_ch = self.cfg.get("STREAM", "default_channel", fallback="pop-rock-folk")
        if self.cur_ch not in KEY_TO_LABEL:
            self.cur_ch = "pop-rock-folk"
        self.auto_play = self.cfg.getboolean("STREAM", "auto_play", fallback=True)
        self.volume = max(0, min(100, self.cfg.getint("STREAM", "volume", fallback=85)))
        self.sync_delay = self.cfg.getint("STREAM", "sync_delay_ms", fallback=3800) / 1000.0

        self.playing = False
        self.tuning = False
        self.muted_flag = False
        self.meta_cache = {}
        self.first_meta = True
        self.cc_url = ""
        self.marquee_text = "FREE'VERSE SUBSPACE RELAY"
        self.marquee_idx = 0
        self.running = True
        self.stream_gen = 0
        self.ice_src = None
        self.audio_dev = None
        self.vol_popup = None
        self.vol_scale = None
        self._save_timer = None

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.geometry(f"{self.win_w}x{self.win_h}+{self.pos_x}+{self.pos_y}")
        self.root.configure(bg=self.border)
        self.root.update_idletasks()
        self.root.attributes("-alpha", self.alpha)
        if self.topmost:
            self.root.attributes("-topmost", True)

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Cockpit.TCombobox",
            fieldbackground=self.btn_bg,
            background=self.btn_bg,
            foreground=self.fg,
            arrowcolor=self.border,
            borderwidth=0,
            padding=1,
        )
        style.map(
            "Cockpit.TCombobox",
            fieldbackground=[("readonly", self.btn_bg)],
            foreground=[("readonly", self.fg)],
            selectbackground=[("readonly", self.btn_bg)],
            selectforeground=[("readonly", self.fg)],
        )

        # Razor-thin 1px outer frame
        self.inner = tk.Frame(self.root, bg=self.bg, bd=0, highlightthickness=0)
        self.inner.place(x=1, y=1, width=self.win_w - 2, height=self.win_h - 2)

        self.grip = tk.Label(
            self.inner, text="⋮⋮", bg=self.bg, fg=self.border,
            font=("Consolas", 9, "bold"), cursor="fleur", padx=4
        )
        self.grip.pack(side="left", fill="y")
        self.grip.bind("<ButtonPress-1>", self._start_drag)
        self.grip.bind("<B1-Motion>", self._on_drag)
        self.grip.bind("<ButtonRelease-1>", self._stop_drag)

        self.play_btn = tk.Button(
            self.inner, text="▶", bg=self.btn_bg, fg=self.fg,
            activebackground=self.accent, activeforeground="#040811",
            bd=0, highlightthickness=0,
            font=("Segoe UI", 8, "bold"), width=3, cursor="hand2",
            command=self.toggle_play
        )
        self.play_btn.pack(side="left", padx=(1, 3), pady=2, fill="y")

        self.ch_var = tk.StringVar(value=KEY_TO_LABEL[self.cur_ch])
        self.combo = ttk.Combobox(
            self.inner, textvariable=self.ch_var,
            values=[lbl for _, lbl, _ in CHANNELS],
            state="readonly", width=13, style="Cockpit.TCombobox",
            font=("Segoe UI", 8, "bold")
        )
        self.combo.pack(side="left", padx=(0, 4), pady=2)
        self.combo.bind("<<ComboboxSelected>>", self._on_select_channel)

        self.close_btn = tk.Button(
            self.inner, text="✕", bg=self.bg, fg=self.muted,
            activebackground="#ef4444", activeforeground="#ffffff",
            bd=0, highlightthickness=0, font=("Segoe UI", 8, "bold"), padx=6, cursor="hand2",
            command=self.quit_app
        )
        self.close_btn.pack(side="right", fill="y")

        self.vol_btn = tk.Button(
            self.inner, text=f"VOL {self.volume}%", bg=self.btn_bg, fg=self.fg,
            activebackground=self.accent, activeforeground="#040811",
            bd=0, highlightthickness=0, font=("Segoe UI", 7, "bold"), padx=6, cursor="hand2",
            command=self._toggle_vol_popup
        )
        self.vol_btn.pack(side="right", padx=(2, 3), pady=2, fill="y")
        self.vol_btn.bind("<Button-3>", lambda _e: self.toggle_mute())

        self.cc_btn = tk.Button(
            self.inner, text="CC", bg=self.bg, fg=self.cc_col,
            bd=0, highlightthickness=0, font=("Segoe UI", 7, "bold"), padx=4, cursor="hand2",
            command=self._open_cc
        )

        self.np_lbl = tk.Label(
            self.inner, text=self.marquee_text, bg=self.bg, fg=self.fg,
            font=("Segoe UI", 8), anchor="w", padx=5
        )
        self.np_lbl.pack(side="left", fill="both", expand=True)

        # Mouse-wheel volume across bar (excluding channel dropdown)
        for w in (self.vol_btn, self.np_lbl, self.grip, self.play_btn, self.cc_btn, self.inner):
            w.bind("<MouseWheel>", self._on_mousewheel)

        self._render_play_btn()
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self.root.after(220, self._tick_marquee)

        if self.auto_play:
            self.root.after(150, lambda: self.start_stream(self.cur_ch))

    def _start_drag(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event):
        x = self.root.winfo_x() + (event.x - self._drag_x)
        y = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{x}+{y}")
        if self.vol_popup and self.vol_popup.winfo_exists():
            self.vol_popup.destroy()

    def _stop_drag(self, _event):
        self.pos_x = self.root.winfo_x()
        self.pos_y = self.root.winfo_y()
        self._save_config()

    def _schedule_save(self):
        if self._save_timer is not None:
            try:
                self.root.after_cancel(self._save_timer)
            except Exception:
                pass
        self._save_timer = self.root.after(400, self._save_config)

    def _save_config(self):
        self._save_timer = None
        try:
            for sec in ("WINDOW", "STREAM"):
                if not self.cfg.has_section(sec):
                    self.cfg.add_section(sec)
            self.cfg["WINDOW"]["pos_x"] = str(self.pos_x)
            self.cfg["WINDOW"]["pos_y"] = str(self.pos_y)
            self.cfg["STREAM"]["default_channel"] = self.cur_ch
            self.cfg["STREAM"]["volume"] = str(self.volume)
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                self.cfg.write(f)
        except Exception:
            pass

    def _render_play_btn(self):
        if self.tuning:
            self.play_btn.configure(text="⏳", bg="#f59e0b", fg="#040811")
        elif self.playing:
            self.play_btn.configure(text="■", bg=self.accent, fg="#040811")
        else:
            self.play_btn.configure(text="▶", bg=self.btn_bg, fg=self.fg)

    def _on_select_channel(self, _event):
        lbl = self.ch_var.get()
        key = LABEL_TO_KEY.get(lbl, "pop-rock-folk")
        self.start_stream(key)

    def toggle_play(self):
        if self.playing or self.tuning:
            self.stop_stream()
        else:
            self.start_stream(self.cur_ch)

    def _close_audio(self):
        try:
            if self.audio_dev:
                self.audio_dev.close()
        except Exception:
            pass
        try:
            if self.ice_src:
                self.ice_src.close()
        except Exception:
            pass
        self.audio_dev = None
        self.ice_src = None

    def start_stream(self, ch_key: str):
        self.cur_ch = ch_key
        self.ch_var.set(KEY_TO_LABEL[ch_key])
        self.stream_gen += 1
        gen = self.stream_gen
        self.tuning = True
        self.playing = False
        self._render_play_btn()
        self._refresh_nowplaying()
        self._save_config()
        url = KEY_TO_URL[ch_key]
        threading.Thread(target=self._audio_worker, args=(url, gen), daemon=True).start()

    def _audio_worker(self, url: str, gen: int):
        self._close_audio()
        try:
            src = HttpsAudioSource(url)
            fmt = miniaudio.SampleFormat.SIGNED16
            dev = miniaudio.PlaybackDevice(
                output_format=fmt,
                nchannels=2,
                sample_rate=44100
            )
            stream = miniaudio.stream_any(
                src, output_format=fmt, nchannels=2, sample_rate=44100
            )
            next(stream)
            if gen != self.stream_gen or not self.running:
                dev.close()
                src.close()
                return
            self.ice_src = src
            self.audio_dev = dev
            self.tuning = False
            self.playing = True
            self.root.after(0, self._render_play_btn)
            self.root.after(0, self._refresh_nowplaying)

            def audio_pump():
                required_frames = yield b""
                while gen == self.stream_gen and self.running:
                    try:
                        pcm = stream.send(required_frames)
                        gain = 0.0 if self.muted_flag else (self.volume / 100.0)
                        if gain < 0.999:
                            for i in range(len(pcm)):
                                pcm[i] = int(pcm[i] * gain)
                        required_frames = yield pcm
                    except Exception:
                        break

            self.pump = audio_pump()
            next(self.pump)
            dev.start(self.pump)
        except Exception as e:
            if gen == self.stream_gen:
                self.tuning = False
                self.playing = False
                self.marquee_text = f"RELAY ERROR: {e}"
                self.root.after(0, self._render_play_btn)

    def stop_stream(self):
        self.stream_gen += 1
        self._close_audio()
        self.tuning = False
        self.playing = False
        self._render_play_btn()
        self._refresh_nowplaying()

    def _toggle_vol_popup(self):
        if self.vol_popup and self.vol_popup.winfo_exists():
            self.vol_popup.destroy()
            self.vol_popup = None
            self.vol_scale = None
            return
        pop = tk.Toplevel(self.root)
        pop.overrideredirect(True)
        pop.configure(bg=self.border)
        if self.topmost:
            pop.attributes("-topmost", True)
        bx = self.vol_btn.winfo_rootx()
        by = self.root.winfo_rooty()
        sh = self.root.winfo_screenheight()
        pop_w, pop_h = 44, 118
        py = by + self.win_h + 2 if (by + self.win_h + pop_h + 10) < sh else (by - pop_h - 2)
        pop.geometry(f"{pop_w}x{pop_h}+{bx}+{py}")

        frm = tk.Frame(pop, bg=self.bg)
        frm.place(x=1, y=1, width=pop_w - 2, height=pop_h - 2)

        sc = tk.Scale(
            frm, from_=100, to=0, orient="vertical", showvalue=False,
            length=84, sliderlength=12, width=10, bg=self.bg, fg=self.accent,
            troughcolor=self.btn_bg, highlightthickness=0, bd=0,
            command=self._on_volume
        )
        sc.set(self.volume)
        sc.pack(pady=(6, 2))

        mb = tk.Button(
            frm, text="MUTE" if not self.muted_flag else "UNMUTE",
            bg=self.btn_bg, fg="#ef4444" if self.muted_flag else self.muted,
            bd=0, highlightthickness=0, font=("Segoe UI", 6, "bold"), cursor="hand2",
            command=lambda: (self.toggle_mute(), pop.destroy())
        )
        mb.pack(fill="x", padx=3, pady=(0, 3))
        for w in (pop, frm, sc):
            w.bind("<MouseWheel>", self._on_mousewheel)
        pop.bind("<FocusOut>", lambda _e: pop.destroy())
        pop.focus_force()
        self.vol_popup = pop
        self.vol_scale = sc

    def _on_mousewheel(self, event):
        step = 5 if event.delta > 0 else -5
        if self.muted_flag and step > 0:
            self.muted_flag = False
        self.volume = max(0, min(100, self.volume + step))
        self.vol_btn.configure(
            text="MUTE" if self.muted_flag else f"VOL {self.volume}%",
            fg="#ef4444" if self.muted_flag else self.fg
        )
        if self.vol_scale and self.vol_scale.winfo_exists():
            self.vol_scale.set(self.volume)
        self._schedule_save()
        return "break"

    def _on_volume(self, val):
        self.volume = int(float(val))
        if not self.muted_flag:
            self.vol_btn.configure(text=f"VOL {self.volume}%", fg=self.fg)
        self._schedule_save()

    def toggle_mute(self):
        self.muted_flag = not self.muted_flag
        self.vol_btn.configure(
            text="MUTE" if self.muted_flag else f"VOL {self.volume}%",
            fg="#ef4444" if self.muted_flag else self.fg
        )

    def _open_cc(self):
        if self.cc_url:
            webbrowser.open(self.cc_url)

    def _poll_loop(self):
        while self.running:
            try:
                req = urllib.request.Request(
                    f"{META_URL}?t={int(time.time())}",
                    headers={"User-Agent": "FreeVerse-Autoradio/1.1"}
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    fresh = json.loads(resp.read().decode("utf-8"))
                if self.first_meta:
                    self.first_meta = False
                    self.meta_cache = fresh
                    self.root.after(0, self._refresh_nowplaying)
                else:
                    time.sleep(self.sync_delay)
                    self.meta_cache = fresh
                    self.root.after(0, self._refresh_nowplaying)
            except Exception:
                pass
            time.sleep(1.5)

    def _refresh_nowplaying(self):
        info = self.meta_cache.get(self.cur_ch, {})
        disp = info.get("display", "")
        lic = info.get("license", "")
        if self.tuning:
            txt = "Locking subspace carrier..."
        elif disp:
            txt = disp
        else:
            txt = "FREE'VERSE SUBSPACE RELAY"
        if txt != self.marquee_text:
            self.marquee_text = txt
            self.marquee_idx = 0
        self.cc_url = lic or ""
        if self.cc_url:
            if not self.cc_btn.winfo_ismapped():
                self.cc_btn.pack(side="right", before=self.vol_btn)
        else:
            if self.cc_btn.winfo_ismapped():
                self.cc_btn.pack_forget()

    def _tick_marquee(self):
        if not self.running:
            return
        max_chars = max(20, (self.win_w - 255) // 6)
        txt = self.marquee_text
        if len(txt) <= max_chars:
            self.np_lbl.configure(text=txt)
        else:
            padded = txt + "   •   "
            pos = self.marquee_idx % len(padded)
            view = (padded[pos:] + padded[:pos])[:max_chars]
            self.np_lbl.configure(text=view)
            self.marquee_idx += 1
        self.root.after(220, self._tick_marquee)

    def quit_app(self):
        self.running = False
        self._save_config()
        self._close_audio()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    CockpitAutoradio().run()