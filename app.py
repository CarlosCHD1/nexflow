"""
NexFlow — Ditado Inteligente por Voz com IA & Gravador Studio Broadcast
Design Minimalista Nexbrand (Preto Grafite, Laranja Vivo e Bege Clarinho).
"""

import ctypes
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
import webbrowser
from pathlib import Path
from typing import Dict, Any, List

from PIL import Image, ImageTk

from config import (
    APP_NAME,
    load_config,
    save_config,
    load_history,
    add_history_entry,
    get_resource_path,
    get_audios_dir,
    add_audio_recording_entry,
)
from audio_recorder import AudioRecorder
from transcriber import HybridTranscriber
from win32_utils import (
    GlobalHotkeyListener,
    HOTKEY_PRESETS,
    capture_custom_hotkey,
    get_foreground_window,
    play_sound_cue,
)
from floating_pill import FloatingPillOverlay
from platform_adapter import (
    is_windows,
    inject_text_cross_platform,
    open_folder_cross_platform,
    configure_startup_cross_platform,
)
from licensing import (
    is_activated,
    activate_license,
    get_machine_fingerprint,
)

if is_windows():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class NexFlowApp:
    # Paleta Oficial Nexbrand: Preto Grafite, Laranja Vivo e Bege Clarinho
    BG_MAIN = "#121211"         # Preto Grafite Profundo
    BG_CARD = "#1A1918"         # Grafite Superfície
    BG_INPUT = "#242321"        # Grafite Campo
    BORDER_COL = "#2E2C29"      # Borda Grafite Sutil
    ACCENT = "#FF5A1F"          # Laranja Vivo Nexbrand
    ACCENT_HOVER = "#E04812"    # Laranja Intenso
    CREAM = "#F5F0E6"           # Bege Clarinho Principal
    TEXT_SECONDARY = "#A8A296"  # Bege Acinzentado Suave
    TEXT_MUTED = "#6E6A61"      # Grafite Médio
    DANGER = "#EF4444"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.config: Dict[str, Any] = load_config()
        self.config["tool_enabled"] = True
        save_config(self.config)
        self.history: List[Dict[str, Any]] = load_history()
        self._is_recording_audio = False
        self._audio_rec_folder = get_audios_dir()

        configure_startup_cross_platform(bool(self.config.get("start_with_windows", True)))

        self.recorder = AudioRecorder(on_auto_silence_stop=self._trigger_stop_from_ui)
        self.transcriber = HybridTranscriber(on_status_change=self._on_transcriber_status)
        self._is_processing = False
        self._target_hwnd: int = 0

        self._setup_main_window()
        self._build_minimalist_ui()

        self.pill = FloatingPillOverlay(
            root=self.root,
            get_waveform_bars=lambda: self.recorder.waveform_bars,
            get_voice_level=lambda: self.recorder.current_level,
            get_recording_duration=self.recorder.get_duration,
            on_open_settings=self.show_main_window,
            on_stop_clicked=self._trigger_stop_from_ui,
            on_cancel_clicked=self._trigger_cancel_from_ui,
            on_position_changed=self._on_pill_moved,
            initial_x=self.config.get("pill_x"),
            initial_y=self.config.get("pill_y"),
            hotkey_label=self.config.get("hotkey_label", "Control (Ctrl)"),
            visibility_mode=self.config.get("pill_visibility", "always"),
        )
        self.pill.update_preferences(
            hotkey_label=self.config.get("hotkey_label", "Control (Ctrl)"),
            visibility_mode=self.config.get("pill_visibility", "always"),
            tool_enabled=True,
        )

        self.hotkey_listener = GlobalHotkeyListener(
            get_hotkey_codes=lambda: self.config.get("hotkey_codes", [0x11]),
            get_hotkey_mode=lambda: self.config.get("hotkey_mode", "smart"),
            on_start_recording=self._on_hotkey_start,
            on_stop_recording=self._on_hotkey_stop,
            on_cancel_recording=self._on_hotkey_cancel,
            on_toggle_locked=self._on_hotkey_locked,
            on_master_toggle=self._on_master_toggle,
            on_toggle_audio_recording=self._on_toggle_audio_recording,
            on_silent_abort=self._on_hotkey_silent_abort,
            initial_tool_enabled=True,
        )
        self.hotkey_listener.start()

        if self.config.get("engine_mode", "hybrid") in ("hybrid", "local"):
            self.transcriber.preload_local_model_async(
                self.config.get("local_model", "mobiuslabsgmbh/faster-whisper-large-v3-turbo")
            )

        if not is_activated():
            self.root.after(350, self.show_activation_dialog)

    def _setup_main_window(self) -> None:
        self.root.title(APP_NAME)
        w, h = 480, 520
        self.root.geometry(f"{w}x{h}")
        self.root.minsize(450, 490)
        self.root.configure(bg=self.BG_MAIN)

        try:
            ico_path = get_resource_path(os.path.join("assets", "icon.ico"))
            if ico_path.exists() and is_windows():
                self.root.iconbitmap(str(ico_path))
        except Exception:
            pass

        try:
            png_path = get_resource_path(os.path.join("assets", "icon_64.png"))
            if png_path.exists():
                self._app_icon_photo = ImageTk.PhotoImage(Image.open(str(png_path)))
                self.root.iconphoto(True, self._app_icon_photo)
        except Exception:
            pass

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(20, (sw - w) // 2)
        y = max(30, (sh - h) // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.protocol("WM_DELETE_WINDOW", self.minimize_to_pill)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Nex.TCombobox",
            fieldbackground=self.BG_INPUT,
            background=self.BG_INPUT,
            foreground=self.CREAM,
            arrowcolor=self.ACCENT,
            bordercolor=self.BORDER_COL,
            lightcolor=self.BG_INPUT,
            darkcolor=self.BG_INPUT,
        )
        style.map(
            "Nex.TCombobox",
            fieldbackground=[("readonly", self.BG_INPUT)],
            selectbackground=[("readonly", self.BG_INPUT)],
            selectforeground=[("readonly", self.CREAM)],
        )

    def _build_minimalist_ui(self) -> None:
        main = tk.Frame(self.root, bg=self.BG_MAIN, padx=24, pady=20)
        main.pack(fill="both", expand=True)

        # ------------------------------------------------------------------
        # 1. CABEÇALHO MINIMALISTA
        # ------------------------------------------------------------------
        hdr = tk.Frame(main, bg=self.BG_MAIN)
        hdr.pack(fill="x", pady=(0, 18))

        title_left = tk.Frame(hdr, bg=self.BG_MAIN)
        title_left.pack(side="left")

        dot_canvas = tk.Canvas(title_left, width=12, height=12, bg=self.BG_MAIN, highlightthickness=0, bd=0)
        dot_canvas.pack(side="left", padx=(0, 8))
        dot_canvas.create_oval(2, 2, 10, 10, fill=self.ACCENT, outline="")

        tk.Label(
            title_left,
            text="NexFlow",
            font=("Segoe UI Variable Display", 16, "bold"),
            fg=self.CREAM,
            bg=self.BG_MAIN,
        ).pack(side="left")

        self.lbl_status_pill = tk.Label(
            title_left,
            text="Pronto",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_SECONDARY,
            bg=self.BG_CARD,
            padx=8,
            pady=2,
        )
        self.lbl_status_pill.pack(side="left", padx=(10, 0))

        # Mini equalizador ao vivo no topo
        self.cv_live_wave = tk.Canvas(
            hdr, width=76, height=18, bg=self.BG_MAIN, highlightthickness=0, bd=0
        )
        self.cv_live_wave.pack(side="right", padx=(8, 0))

        tk.Button(
            hdr,
            text="Ocultar",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_CARD,
            fg=self.CREAM,
            activebackground=self.BG_INPUT,
            activeforeground=self.CREAM,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self.minimize_to_pill,
        ).pack(side="right")

        # ------------------------------------------------------------------
        # 2. MODOS DE PODER (Seletor Direto em 1 Clique)
        # ------------------------------------------------------------------
        card_power = tk.Frame(
            main, bg=self.BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_power.pack(fill="x", pady=(0, 12))

        tk.Label(
            card_power,
            text="MODO DE PODER",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(0, 8))

        modes_row = tk.Frame(card_power, bg=self.BG_CARD)
        modes_row.pack(fill="x")
        for i in range(3):
            modes_row.columnconfigure(i, weight=1)

        self._power_buttons: Dict[str, tk.Button] = {}
        power_options = [
            ("smart_ai", "⚡ Inteligente IA"),
            ("clean_fillers", "✨ Limpeza Rápida"),
            ("raw", "🎙️ Literal"),
        ]
        for idx, (mode_key, label_txt) in enumerate(power_options):
            btn = tk.Button(
                modes_row,
                text=label_txt,
                font=("Segoe UI Semibold", 9),
                bd=0,
                pady=8,
                cursor="hand2",
                command=lambda mk=mode_key: self._select_power_mode(mk),
            )
            btn.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0 if idx == 2 else 4))
            self._power_buttons[mode_key] = btn

        self.lbl_power_desc = tk.Label(
            card_power,
            text="",
            font=("Segoe UI", 8),
            fg=self.TEXT_SECONDARY,
            bg=self.BG_CARD,
        )
        self.lbl_power_desc.pack(anchor="w", pady=(8, 0))
        self._refresh_power_mode_buttons()

        # ------------------------------------------------------------------
        # 3. TECLA DE ATALHO
        # ------------------------------------------------------------------
        card_hk = tk.Frame(
            main, bg=self.BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_hk.pack(fill="x", pady=(0, 12))

        hk_top = tk.Frame(card_hk, bg=self.BG_CARD)
        hk_top.pack(fill="x", pady=(0, 8))

        tk.Label(
            hk_top,
            text="TECLA DE ATALHO",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(side="left")

        tk.Label(
            hk_top,
            text="Segure p/ falar ou dê 1 toque",
            font=("Segoe UI", 8),
            fg=self.TEXT_SECONDARY,
            bg=self.BG_CARD,
        ).pack(side="right")

        hk_row = tk.Frame(card_hk, bg=self.BG_CARD)
        hk_row.pack(fill="x")

        preset_labels = [p["label"] for p in HOTKEY_PRESETS]
        self.cmb_hotkey = ttk.Combobox(
            hk_row, values=preset_labels, state="readonly", style="Nex.TCombobox"
        )
        current_codes = self.config.get("hotkey_codes", [0x11])
        matched_preset = next(
            (p["label"] for p in HOTKEY_PRESETS if p["codes"] == current_codes),
            self.config.get("hotkey_label", "Control (Ctrl)"),
        )
        self.cmb_hotkey.set(matched_preset)
        self.cmb_hotkey.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=3)
        self.cmb_hotkey.bind("<<ComboboxSelected>>", self._on_preset_hotkey_selected)

        self.btn_record_hk = tk.Button(
            hk_row,
            text="Definir Outra",
            font=("Segoe UI Semibold", 9),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.ACCENT,
            activeforeground="#FFFFFF",
            bd=0,
            padx=14,
            pady=6,
            cursor="hand2",
            command=self._start_custom_hotkey_capture,
        )
        self.btn_record_hk.pack(side="right")

        # ------------------------------------------------------------------
        # 4. GRAVADOR STUDIO (ALT + A) & PASTA DE GRAVAÇÕES
        # ------------------------------------------------------------------
        card_audio = tk.Frame(
            main, bg=self.BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_audio.pack(fill="x", pady=(0, 12))

        tk.Label(
            card_audio,
            text="GRAVAÇÕES DE ÁUDIO (ALT + A)",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(0, 8))

        audio_row = tk.Frame(card_audio, bg=self.BG_CARD)
        audio_row.pack(fill="x")

        tk.Button(
            audio_row,
            text="📁 Abrir Pasta de Gravações",
            font=("Segoe UI Semibold", 9),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.BORDER_COL,
            activeforeground=self.CREAM,
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self._open_audios_folder,
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_rec_audio_ui = tk.Button(
            audio_row,
            text="⏺ Gravar (Alt + A)",
            font=("Segoe UI Semibold", 9),
            bg=self.ACCENT,
            fg="#FFFFFF",
            activebackground=self.ACCENT_HOVER,
            activeforeground="#FFFFFF",
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self._on_toggle_audio_recording,
        )
        self.btn_rec_audio_ui.pack(side="right")

        # ------------------------------------------------------------------
        # 5. CHAVE DE API (Minimalista)
        # ------------------------------------------------------------------
        card_api = tk.Frame(
            main, bg=self.BG_CARD, padx=16, pady=12, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_api.pack(fill="x")

        api_hdr = tk.Frame(card_api, bg=self.BG_CARD)
        api_hdr.pack(fill="x", pady=(0, 6))

        tk.Label(
            api_hdr,
            text="CHAVE DE API (GROQ CLOUD)",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(side="left")

        lbl_get_key = tk.Label(
            api_hdr,
            text="Obter chave ↗",
            font=("Segoe UI", 8),
            fg=self.ACCENT,
            bg=self.BG_CARD,
            cursor="hand2",
        )
        lbl_get_key.pack(side="right")
        lbl_get_key.bind("<Button-1>", lambda e: webbrowser.open("https://console.groq.com/keys"))

        api_row = tk.Frame(card_api, bg=self.BG_CARD)
        api_row.pack(fill="x")

        self.ent_groq_key = tk.Entry(
            api_row,
            bg=self.BG_INPUT,
            fg=self.CREAM,
            insertbackground=self.ACCENT,
            relief="flat",
            font=("Consolas", 9),
            show="•",
        )
        self.ent_groq_key.insert(0, self.config.get("groq_api_key", ""))
        self.ent_groq_key.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))

        self.btn_save_key = tk.Button(
            api_row,
            text="Salvar",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.ACCENT,
            activeforeground="#FFFFFF",
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._save_api_key,
        )
        self.btn_save_key.pack(side="right")

        self._tick_dashboard_visualizer()

    def _select_power_mode(self, mode_key: str) -> None:
        self.config["cleanup_level"] = mode_key
        save_config(self.config)
        self._refresh_power_mode_buttons()

    def _refresh_power_mode_buttons(self) -> None:
        cur = self.config.get("cleanup_level", "smart_ai")
        descriptions = {
            "smart_ai": "Remove vícios ('ééé', 'tipo'), corrige gramática e pontua automaticamente.",
            "clean_fillers": "Limpeza instantânea de hesitações e palavras repetidas (0ms).",
            "raw": "Transcreve exatamente palavra por palavra sem alterações.",
        }
        for mk, btn in self._power_buttons.items():
            if mk == cur:
                btn.configure(bg=self.ACCENT, fg="#FFFFFF", activebackground=self.ACCENT_HOVER)
            else:
                btn.configure(bg=self.BG_INPUT, fg=self.TEXT_SECONDARY, activebackground=self.BORDER_COL)
        self.lbl_power_desc.configure(text=descriptions.get(cur, ""))

    def _save_api_key(self) -> None:
        self.config["groq_api_key"] = self.ent_groq_key.get().strip()
        save_config(self.config)
        self.btn_save_key.configure(text="✓ Salvo", bg=self.ACCENT, fg="#FFFFFF")
        self.root.after(1200, lambda: self.btn_save_key.configure(text="Salvar", bg=self.BG_INPUT, fg=self.CREAM))

    def _on_preset_hotkey_selected(self, event=None) -> None:
        sel_label = self.cmb_hotkey.get()
        matched = next((p for p in HOTKEY_PRESETS if p["label"] == sel_label), None)
        if matched:
            self.config["hotkey_codes"] = list(matched["codes"])
            self.config["hotkey_label"] = matched["label"]
            save_config(self.config)
            self.pill.update_preferences(
                hotkey_label=matched["label"],
                visibility_mode=self.config.get("pill_visibility", "always"),
                tool_enabled=bool(self.config.get("tool_enabled", True)),
            )

    def _start_custom_hotkey_capture(self) -> None:
        self.btn_record_hk.configure(text="Aperte a tecla...", bg=self.ACCENT, fg="#FFFFFF")
        self.root.update_idletasks()

        def _bg():
            codes, label = capture_custom_hotkey(timeout_s=5.0)
            def _done():
                self.btn_record_hk.configure(text="Definir Outra", bg=self.BG_INPUT, fg=self.CREAM)
                if codes and label:
                    self.config["hotkey_codes"] = codes
                    self.config["hotkey_label"] = label
                    self.cmb_hotkey.set(label)
                    save_config(self.config)
                    self.pill.update_preferences(
                        hotkey_label=label,
                        visibility_mode=self.config.get("pill_visibility", "always"),
                        tool_enabled=bool(self.config.get("tool_enabled", True)),
                    )
            self.root.after(0, _done)
        threading.Thread(target=_bg, daemon=True).start()

    def _tick_dashboard_visualizer(self) -> None:
        try:
            if self.root.winfo_viewable() and hasattr(self, "cv_live_wave"):
                self.cv_live_wave.delete("all")
                bars = self.recorder.waveform_bars
                is_rec = self.recorder.is_recording
                h = 18
                cy = h // 2
                for i in range(9):
                    val = bars[i] if (is_rec and i < len(bars)) else 0.14
                    bh = max(3, int(val * 16))
                    bx = 8 + i * 7
                    col = self.ACCENT if (is_rec and val > 0.18) else (self.CREAM if is_rec else self.BORDER_COL)
                    self.cv_live_wave.create_line(
                        bx, cy - bh // 2, bx, cy + bh // 2, fill=col, width=3, capstyle="round"
                    )
                if is_rec:
                    dur = self.recorder.get_duration()
                    self.lbl_status_pill.configure(text=f"Ouvindo ({dur:.1f}s)", fg=self.ACCENT)
                elif self._is_processing:
                    self.lbl_status_pill.configure(text="Transcrevendo...", fg=self.CREAM)
                else:
                    self.lbl_status_pill.configure(text="Pronto", fg=self.TEXT_SECONDARY)
        except Exception:
            pass
        delay = 25 if (self.recorder.is_recording or self._is_processing) else 150
        self.root.after(delay, self._tick_dashboard_visualizer)

    def _on_master_toggle(self, enabled: bool) -> None:
        self.config["tool_enabled"] = enabled
        save_config(self.config)
        play_sound_cue("enable_tool" if enabled else "disable_tool", enabled=self.config.get("sound_feedback", True))

        def _ui():
            hk_label = self.config.get("hotkey_label", "Control (Ctrl)")
            self.pill.update_preferences(
                hotkey_label=hk_label,
                visibility_mode=self.config.get("pill_visibility", "always"),
                tool_enabled=enabled,
            )
            if enabled:
                self.pill.set_state("done", "✓ Ativado", auto_revert_s=1.0)
            else:
                self.pill.set_state("cancelled", "⏸ Pausado", auto_revert_s=1.2)
        self.root.after(0, _ui)

    def _on_pill_moved(self, new_x: int, new_y: int) -> None:
        self.config["pill_x"] = new_x
        self.config["pill_y"] = new_y
        save_config(self.config)

    def _on_transcriber_status(self, msg: str) -> None:
        pass

    # --- FLUXO DE GRAVAÇÃO E TRANSCRIÇÃO (DITADO) ---
    def _on_hotkey_start(self, submode: str) -> None:
        if not is_activated():
            self.root.after(0, self.show_activation_dialog)
            return
        if self._is_processing:
            return
        self._target_hwnd = get_foreground_window()
        mic_id = self.config.get("mic_device_id", -1)
        self.recorder.start(device_id=mic_id, allow_auto_silence_stop=(submode != "hold"), sample_rate=16000)
        play_sound_cue("start", enabled=self.config.get("sound_feedback", True))

        pill_state = "recording_locked" if submode == "toggle" else "recording_hold"
        self.root.after(0, lambda: self.pill.set_state(pill_state))

    def _on_hotkey_locked(self) -> None:
        self.recorder.auto_stop_on_silence = True
        self.root.after(0, lambda: self.pill.set_state("recording_locked"))

    def _on_hotkey_cancel(self) -> None:
        self.recorder.cancel()
        play_sound_cue("cancel", enabled=self.config.get("sound_feedback", True))
        self.root.after(0, lambda: self.pill.set_state("cancelled", "✕ Cancelado", auto_revert_s=0.9))

    def _on_hotkey_silent_abort(self) -> None:
        self.recorder.cancel()
        self.root.after(0, lambda: self.pill.set_state("idle"))

    def _trigger_stop_from_ui(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self._stop_audio_file_recording()
            return
        self.hotkey_listener.notify_recording_stopped_externally()
        self._on_hotkey_stop()

    def _trigger_cancel_from_ui(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self._cancel_audio_file_recording()
            return
        self.hotkey_listener.notify_recording_stopped_externally()
        self._on_hotkey_cancel()

    def _on_hotkey_stop(self) -> None:
        if not self.recorder.is_recording or self._is_processing:
            return

        self._is_processing = True
        play_sound_cue("stop", enabled=self.config.get("sound_feedback", True))
        audio_f32, wav_bytes, duration_s = self.recorder.stop()

        self.root.after(0, lambda: self.pill.set_state("processing", "Transcrevendo..."))

        def _worker():
            t0 = time.perf_counter()
            try:
                raw_text, final_text, engine_used = self.transcriber.process_audio(
                    audio_float32=audio_f32,
                    wav_bytes=wav_bytes,
                    duration_s=duration_s,
                    config=self.config,
                    on_stage=lambda st: self.root.after(0, lambda: self.pill.set_state("processing", st)),
                )
                elapsed = time.perf_counter() - t0

                if not final_text:
                    self.root.after(0, lambda: self.pill.set_state("cancelled", "Sem fala", auto_revert_s=0.9))
                    return

                inject_text_cross_platform(final_text, target_hwnd=self._target_hwnd)
                play_sound_cue("done", enabled=self.config.get("sound_feedback", True))

                words_count = len(final_text.split())
                self.config["stats_total_words"] = self.config.get("stats_total_words", 0) + words_count
                self.config["stats_total_dictations"] = self.config.get("stats_total_dictations", 0) + 1
                self.config["stats_seconds_recorded"] = round(self.config.get("stats_seconds_recorded", 0.0) + duration_s, 1)
                save_config(self.config)

                self.history = add_history_entry(raw_text, final_text, duration_s, engine_used)
                self.root.after(0, lambda: self.pill.set_state("done", f"✓ ({elapsed:.1f}s)", auto_revert_s=0.9))
            except Exception as e:
                print(f"[App] Erro na transcrição: {e}")
                self.root.after(0, lambda: self.pill.set_state("cancelled", "Erro", auto_revert_s=1.4))
            finally:
                self._is_processing = False

        threading.Thread(target=_worker, daemon=True).start()

    # --- GRAVADOR STUDIO (ALT + A) ---
    def _on_toggle_audio_recording(self) -> None:
        if not is_activated():
            self.root.after(0, self.show_activation_dialog)
            return
        if not getattr(self, "_is_recording_audio", False):
            self._start_audio_file_recording()
        else:
            self._stop_audio_file_recording()

    def _update_audio_btn_text(self, is_recording: bool) -> None:
        if hasattr(self, "btn_rec_audio_ui"):
            if is_recording:
                self.btn_rec_audio_ui.configure(text="⏹ Parar e Salvar", bg=self.DANGER)
            else:
                self.btn_rec_audio_ui.configure(text="⏺ Gravar (Alt + A)", bg=self.ACCENT)

    def _start_audio_file_recording(self) -> None:
        if self._is_processing:
            return
        if self.recorder.is_recording:
            self.recorder.cancel()

        self._is_recording_audio = True
        mic_id = self.config.get("mic_device_id", -1)
        sr = int(self.config.get("audio_recorder_sample_rate", 48000))

        self.recorder.start(device_id=mic_id, allow_auto_silence_stop=False, sample_rate=sr)
        play_sound_cue("start", enabled=self.config.get("sound_feedback", True))

        self.root.after(0, lambda: self.pill.set_state("recording_audio", "Gravando Áudio"))
        self.root.after(0, lambda: self._update_audio_btn_text(True))

    def _stop_audio_file_recording(self) -> None:
        if not getattr(self, "_is_recording_audio", False) or not self.recorder.is_recording:
            return

        self._is_recording_audio = False
        self.root.after(0, lambda: self._update_audio_btn_text(False))
        play_sound_cue("stop", enabled=self.config.get("sound_feedback", True))

        audio_f32, wav_bytes, duration_s = self.recorder.stop()
        if duration_s < 0.35 or not wav_bytes:
            self.root.after(0, lambda: self.pill.set_state("cancelled", "Muito curto", auto_revert_s=1.0))
            return

        dest_folder = self._audio_rec_folder
        try:
            dest_folder.mkdir(parents=True, exist_ok=True)
            timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
            filename = f"Gravacao_{timestamp}.wav"
            out_file = dest_folder / filename
            out_file.write_bytes(wav_bytes)

            add_audio_recording_entry(filename=filename, filepath=str(out_file), duration_s=duration_s, size_bytes=len(wav_bytes))
            self.config["stats_audio_recordings_count"] = self.config.get("stats_audio_recordings_count", 0) + 1
            save_config(self.config)

            play_sound_cue("done", enabled=self.config.get("sound_feedback", True))
            self.root.after(0, lambda: self.pill.set_state("done", "✓ Áudio Salvo!", auto_revert_s=1.8))
        except Exception as e:
            print(f"[Studio] Erro ao gravar: {e}")
            self.root.after(0, lambda: self.pill.set_state("cancelled", "Erro ao salvar", auto_revert_s=1.5))

    def _cancel_audio_file_recording(self) -> None:
        self._is_recording_audio = False
        self.recorder.cancel()
        self.root.after(0, lambda: self._update_audio_btn_text(False))
        play_sound_cue("cancel", enabled=self.config.get("sound_feedback", True))
        self.root.after(0, lambda: self.pill.set_state("cancelled", "✕ Descartado", auto_revert_s=1.0))

    def _open_audios_folder(self) -> None:
        try:
            open_folder_cross_platform(str(self._audio_rec_folder))
        except Exception as e:
            messagebox.showerror("Erro", f"Não foi possível abrir a pasta:\n{e}")

    def show_activation_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Ativar NexFlow")
        dlg.geometry("420x320")
        dlg.configure(bg=self.BG_MAIN)
        dlg.transient(self.root)
        dlg.grab_set()

        content = tk.Frame(dlg, bg=self.BG_MAIN, padx=24, pady=20)
        content.pack(fill="both", expand=True)

        tk.Label(content, text="Ativar NexFlow", font=("Segoe UI Variable Display", 14, "bold"), fg=self.CREAM, bg=self.BG_MAIN).pack(anchor="w")
        tk.Label(content, text="Insira sua chave de licença para desbloquear:", font=("Segoe UI", 9), fg=self.TEXT_SECONDARY, bg=self.BG_MAIN).pack(anchor="w", pady=(4, 14))

        ent_key = tk.Entry(content, bg=self.BG_INPUT, fg=self.CREAM, insertbackground=self.ACCENT, relief="flat", font=("Consolas", 10))
        ent_key.pack(fill="x", ipady=7, pady=(0, 12))
        ent_key.focus_set()

        lbl_msg = tk.Label(content, text="", font=("Segoe UI", 8), bg=self.BG_MAIN)
        lbl_msg.pack(pady=(0, 8))

        def _do_activate():
            ok, msg = activate_license(ent_key.get().strip(), "")
            if ok:
                lbl_msg.configure(text=f"✓ {msg}", fg=self.ACCENT)
                dlg.after(800, dlg.destroy)
            else:
                lbl_msg.configure(text=f"✕ {msg}", fg=self.DANGER)

        tk.Button(
            content, text="Ativar Licença", font=("Segoe UI Semibold", 10), bg=self.ACCENT,
            fg="#FFFFFF", activebackground=self.ACCENT_HOVER, bd=0, padx=16, ipady=6, cursor="hand2", command=_do_activate
        ).pack(fill="x")

        tk.Label(content, text=f"ID: {get_machine_fingerprint()}", font=("Consolas", 7), fg=self.TEXT_MUTED, bg=self.BG_MAIN).pack(pady=(12, 0))

    def show_main_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def minimize_to_pill(self) -> None:
        self.root.withdraw()
        self.pill.win.deiconify()

    def quit_app(self) -> None:
        try:
            self.hotkey_listener.stop()
            self.recorder.cancel()
            self.pill.win.destroy()
            self.root.destroy()
        except Exception:
            pass
        sys.exit(0)


def _ensure_single_instance_and_logging() -> None:
    base_dir = Path(__file__).resolve().parent
    log_path = base_dir / "nexflow.log"
    pid_path = base_dir / "app.pid"

    try:
        log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = log_file
        sys.stderr = log_file
    except Exception:
        pass

    if pid_path.exists() and is_windows():
        try:
            import subprocess
            old_pid = int(pid_path.read_text(encoding="utf-8").strip())
            if old_pid != os.getpid():
                subprocess.run(["taskkill", "/F", "/PID", str(old_pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.15)
        except Exception:
            pass

    try:
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


def main():
    _ensure_single_instance_and_logging()
    print(f"[Main] Iniciando {APP_NAME} Pro (PID={os.getpid()}, args={sys.argv})")
    root = tk.Tk()
    app = NexFlowApp(root)
    if "--minimized" in sys.argv:
        if is_activated() and (app.config.get("groq_api_key") or app.config.get("engine_mode") == "local"):
            root.after(200, app.minimize_to_pill)
        else:
            root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
