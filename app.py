"""
NexFlow — Ditado Inteligente por Voz, Modo Prompt & Gravador Studio
Design Minimalista Nexbrand (Preto Grafite, Laranja Vivo e Bege Clarinho) com Abas Funcionais e Modo Configurações (⚙️).
"""

import ctypes
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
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
    load_audio_history,
)
from audio_recorder import AudioRecorder, list_microphones
from transcriber import HybridTranscriber, OPENROUTER_FREE_MODELS
from win32_utils import (
    GlobalHotkeyListener,
    HOTKEY_PRESETS,
    capture_custom_hotkey,
    get_foreground_window,
    play_sound_cue,
    set_clipboard_text,
)
from floating_pill import FloatingPillOverlay
from platform_adapter import (
    is_windows,
    inject_text_cross_platform,
    open_folder_cross_platform,
    configure_startup_cross_platform,
)
import nexnote_bridge
from nexnote_ui import open_nexnote_login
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
        self.audio_history: List[Dict[str, Any]] = load_audio_history()
        self.mics = list_microphones()
        self._is_recording_audio = False
        saved_folder = (self.config.get("audio_recorder_folder") or "").strip()
        self._audio_rec_folder = Path(saved_folder) if saved_folder else get_audios_dir()
        self._active_tab = "dictation"

        configure_startup_cross_platform(bool(self.config.get("start_with_windows", True)))

        self.recorder = AudioRecorder(on_auto_silence_stop=self._trigger_stop_from_ui)
        self.transcriber = HybridTranscriber(on_status_change=self._on_transcriber_status)
        self._is_processing = False
        self._target_hwnd: int = 0
        self._note_mode = False  # Alt + N: o ditado vira nota no NexNote

        self._setup_main_window()
        self._build_functional_minimalist_ui()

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
        self._sync_pill_preferences()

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
            on_toggle_note=self._on_toggle_note_recording,
        )
        self.hotkey_listener.start()

        # Notas que ficaram na fila (sem internet) sobem ao abrir o NexFlow.
        threading.Thread(target=self._flush_nexnote_outbox, daemon=True).start()

        if self.config.get("engine_mode", "hybrid") in ("hybrid", "local"):
            self.transcriber.preload_local_model_async(
                self.config.get("local_model", "mobiuslabsgmbh/faster-whisper-large-v3-turbo")
            )

        if not is_activated():
            self.root.after(350, self.show_activation_dialog)

    def _sync_pill_preferences(self) -> None:
        if hasattr(self, "pill"):
            self.pill.update_preferences(
                hotkey_label=self.config.get("hotkey_label", "Control (Ctrl)"),
                visibility_mode=self.config.get("pill_visibility", "always"),
                tool_enabled=bool(self.config.get("tool_enabled", True)),
                active_mode=self.config.get("cleanup_level", "smart_ai"),
            )

    def _setup_main_window(self) -> None:
        self.root.title(APP_NAME)
        w, h = 560, 690  # +70 px para o cartão do NexNote em Configurações
        self.root.geometry(f"{w}x{h}")
        self.root.minsize(520, 650)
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

    def _build_functional_minimalist_ui(self) -> None:
        main = tk.Frame(self.root, bg=self.BG_MAIN, padx=22, pady=16)
        main.pack(fill="both", expand=True)

        # ------------------------------------------------------------------
        # 1. TOPO: LOGO + STATUS + MEDIDOR DE VOZ + ÍCONE ⚙️ CONFIGURAÇÕES
        # ------------------------------------------------------------------
        hdr = tk.Frame(main, bg=self.BG_MAIN)
        hdr.pack(fill="x", pady=(0, 12))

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
            text="● Pronto (Control)",
            font=("Segoe UI Semibold", 8),
            fg=self.CREAM,
            bg=self.BG_CARD,
            padx=9,
            pady=3,
        )
        self.lbl_status_pill.pack(side="left", padx=(10, 0))

        # Botão Ocultar p/ Pílula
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
            pady=5,
            cursor="hand2",
            command=self.minimize_to_pill,
        ).pack(side="right")

        # Botão de Ícone ⚙️ Configurações Rápido no Topo
        self.btn_top_gear = tk.Button(
            hdr,
            text="⚙️",
            font=("Segoe UI", 11),
            bg=self.BG_CARD,
            fg=self.CREAM,
            activebackground=self.ACCENT,
            activeforeground="#FFFFFF",
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=lambda: self._switch_tab("settings"),
        )
        self.btn_top_gear.pack(side="right", padx=(0, 6))

        self.cv_live_wave = tk.Canvas(
            hdr, width=72, height=18, bg=self.BG_MAIN, highlightthickness=0, bd=0
        )
        self.cv_live_wave.pack(side="right", padx=(0, 8))

        # ------------------------------------------------------------------
        # 2. BARRA DE NAVEGAÇÃO FUNCIONAL (4 MODOS CLAROS COM ⚙️ CONFIGURAÇÕES)
        # ------------------------------------------------------------------
        nav_bar = tk.Frame(
            main, bg=self.BG_CARD, padx=5, pady=5, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        nav_bar.pack(fill="x", pady=(0, 12))
        for i in range(4):
            nav_bar.columnconfigure(i, weight=1)

        self._tab_btns: Dict[str, tk.Button] = {}
        tabs_spec = [
            ("dictation", "✍️ Ditado IA"),
            ("prompt", "🧠 Modo Prompt"),
            ("audios", "🎧 Áudios (Alt+A)"),
            ("settings", "⚙️ Configurações"),
        ]
        for idx, (tkey, tlabel) in enumerate(tabs_spec):
            b = tk.Button(
                nav_bar,
                text=tlabel,
                font=("Segoe UI Semibold", 9),
                bd=0,
                pady=7,
                cursor="hand2",
                command=lambda k=tkey: self._switch_tab(k),
            )
            b.grid(row=0, column=idx, sticky="ew", padx=2)
            self._tab_btns[tkey] = b

        self.content_area = tk.Frame(main, bg=self.BG_MAIN)
        self.content_area.pack(fill="both", expand=True)

        self._build_tab_dictation()
        self._build_tab_prompt()
        self._build_tab_audios()
        self._build_tab_settings()

        initial_tab = "prompt" if self.config.get("cleanup_level") == "prompt_mode" else "dictation"
        self._switch_tab(initial_tab)
        self._tick_dashboard_visualizer()

    def _switch_tab(self, tab_key: str) -> None:
        self._active_tab = tab_key
        for k, b in self._tab_btns.items():
            if k == tab_key:
                b.configure(bg=self.ACCENT, fg="#FFFFFF", activebackground=self.ACCENT_HOVER)
            else:
                b.configure(bg=self.BG_CARD, fg=self.TEXT_SECONDARY, activebackground=self.BG_INPUT)

        if hasattr(self, "btn_top_gear"):
            self.btn_top_gear.configure(
                bg=self.ACCENT if tab_key == "settings" else self.BG_CARD,
                fg="#FFFFFF" if tab_key == "settings" else self.CREAM,
            )

        for frame in (self.tab_dictation, self.tab_prompt, self.tab_audios, self.tab_settings):
            frame.pack_forget()

        if tab_key == "dictation":
            if self.config.get("cleanup_level") == "prompt_mode":
                self.config["cleanup_level"] = "smart_ai"
                save_config(self.config)
                self._sync_pill_preferences()
            self._refresh_dictation_submode_buttons()
            self.tab_dictation.pack(fill="both", expand=True)
        elif tab_key == "prompt":
            self._refresh_prompt_tab_state()
            self.tab_prompt.pack(fill="both", expand=True)
        elif tab_key == "audios":
            self._refresh_audio_list()
            self.tab_audios.pack(fill="both", expand=True)
        elif tab_key == "settings":
            self._refresh_router_status_label()
            self.tab_settings.pack(fill="both", expand=True)

    # ==================================================================
    # ABA 1: DITADO IA (Fala -> Texto Fiel sem comer palavras)
    # ==================================================================
    def _build_tab_dictation(self) -> None:
        self.tab_dictation = tk.Frame(self.content_area, bg=self.BG_MAIN)

        card = tk.Frame(
            self.tab_dictation, bg=self.BG_CARD, padx=18, pady=15, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card.pack(fill="x", pady=(0, 10))

        tk.Label(
            card,
            text="✍️ Ditado de Voz Fiel (Sem Comer Palavras)",
            font=("Segoe UI Semibold", 11),
            fg=self.CREAM,
            bg=self.BG_CARD,
        ).pack(anchor="w")

        tk.Label(
            card,
            text="Segure ou dê 1 toque na tecla Control (Ctrl) e fale. Clique no modo de entrega desejado abaixo:",
            font=("Segoe UI", 8),
            fg=self.TEXT_SECONDARY,
            bg=self.BG_CARD,
            wraplength=475,
            justify="left",
        ).pack(anchor="w", pady=(3, 10))

        self._dict_sub_btns: Dict[str, tuple] = {}
        sub_options = [
            (
                "smart_ai",
                "⚡ Revisão Inteligente IA (Ativo — Recomendado)",
                "Preserva 100% das suas palavras, pontua com precisão e limpa apenas hesitações ('ééé', 'hum').",
            ),
            (
                "clean_fillers",
                "✨ Limpeza Instantânea Local (0ms Offline)",
                "Sem passar por LLM na nuvem: apenas pontua o final e remove palavras gaguejadas idênticas.",
            ),
            (
                "raw",
                "🎙️ Transcrição Literal Bruta",
                "Entrega exatamente o texto cru captado pelo Whisper, sem nenhum ajuste.",
            ),
        ]

        for mkey, title_txt, desc_txt in sub_options:
            row_f = tk.Frame(card, bg=self.BG_INPUT, padx=12, pady=8, highlightthickness=1, highlightbackground=self.BORDER_COL, cursor="hand2")
            row_f.pack(fill="x", pady=(0, 6))
            row_f.bind("<Button-1>", lambda e, mk=mkey: self._select_dictation_submode(mk))
            btn = tk.Button(
                row_f,
                text=title_txt,
                font=("Segoe UI Semibold", 9),
                anchor="w",
                bd=0,
                cursor="hand2",
                command=lambda mk=mkey: self._select_dictation_submode(mk),
            )
            btn.pack(fill="x")
            lbl_d = tk.Label(row_f, text=desc_txt, font=("Segoe UI", 8), fg=self.TEXT_SECONDARY, bg=self.BG_INPUT, anchor="w", cursor="hand2")
            lbl_d.pack(fill="x", pady=(2, 0))
            lbl_d.bind("<Button-1>", lambda e, mk=mkey: self._select_dictation_submode(mk))
            self._dict_sub_btns[mkey] = (row_f, btn, lbl_d)

        last_card = tk.Frame(
            self.tab_dictation, bg=self.BG_CARD, padx=16, pady=12, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        last_card.pack(fill="both", expand=True)

        lhdr = tk.Frame(last_card, bg=self.BG_CARD)
        lhdr.pack(fill="x", pady=(0, 6))

        tk.Label(lhdr, text="ÚLTIMO TEXTO / CAMPO DE TESTE", font=("Segoe UI Semibold", 8), fg=self.TEXT_MUTED, bg=self.BG_CARD).pack(side="left")
        tk.Button(
            lhdr,
            text="Copiar Texto",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.ACCENT,
            bd=0,
            padx=10,
            pady=2,
            cursor="hand2",
            command=self._copy_preview_text,
        ).pack(side="right")

        self.txt_preview = tk.Text(
            last_card,
            height=4,
            bg=self.BG_INPUT,
            fg=self.CREAM,
            insertbackground=self.ACCENT,
            relief="flat",
            font=("Segoe UI", 9),
            padx=10,
            pady=8,
            wrap="word",
        )
        self.txt_preview.pack(fill="both", expand=True)
        if self.history:
            self.txt_preview.insert("1.0", self.history[0].get("final_text", ""))
        else:
            self.txt_preview.insert("1.0", "Clique aqui, aperte Control (Ctrl) e fale para testar...")

    def _select_dictation_submode(self, mode_key: str) -> None:
        self.config["cleanup_level"] = mode_key
        save_config(self.config)
        self._refresh_dictation_submode_buttons()
        self._sync_pill_preferences()

    def _refresh_dictation_submode_buttons(self) -> None:
        cur = self.config.get("cleanup_level", "smart_ai")
        if cur == "prompt_mode":
            cur = "smart_ai"
        for mk, (row_f, btn, lbl_d) in self._dict_sub_btns.items():
            if mk == cur:
                row_f.configure(highlightbackground=self.ACCENT, bg="#261C17")
                btn.configure(bg="#261C17", fg=self.ACCENT, activebackground="#261C17", activeforeground=self.CREAM)
                lbl_d.configure(bg="#261C17", fg=self.CREAM)
            else:
                row_f.configure(highlightbackground=self.BORDER_COL, bg=self.BG_INPUT)
                btn.configure(bg=self.BG_INPUT, fg=self.CREAM, activebackground=self.BG_INPUT, activeforeground=self.ACCENT)
                lbl_d.configure(bg=self.BG_INPUT, fg=self.TEXT_SECONDARY)

    # ==================================================================
    # ABA 2: MODO PROMPT (Converte Ideia Falada em Prompt Estruturado)
    # ==================================================================
    def _build_tab_prompt(self) -> None:
        self.tab_prompt = tk.Frame(self.content_area, bg=self.BG_MAIN)

        pcard = tk.Frame(
            self.tab_prompt, bg=self.BG_CARD, padx=18, pady=16, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        pcard.pack(fill="both", expand=True)

        tk.Label(
            pcard,
            text="🧠 Modo Prompt — Arquiteto de Prompts por Voz",
            font=("Segoe UI Semibold", 12),
            fg=self.ACCENT,
            bg=self.BG_CARD,
        ).pack(anchor="w")

        tk.Label(
            pcard,
            text="Transforma qualquer ideia falada em um Prompt Estruturado completo (com Objetivo, Papel do Especialista, Requisitos e Formato) e cola direto onde seu cursor está.",
            font=("Segoe UI", 9),
            fg=self.CREAM,
            bg=self.BG_CARD,
            wraplength=475,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        voice_tip = tk.Frame(pcard, bg="#261C17", padx=14, pady=10, highlightthickness=1, highlightbackground=self.ACCENT)
        voice_tip.pack(fill="x", pady=(0, 14))

        tk.Label(
            voice_tip,
            text="🎙️ COMANDO DE VOZ AUTOMÁTICO (Sempre ativo!):",
            font=("Segoe UI Semibold", 8),
            fg=self.ACCENT,
            bg="#261C17",
        ).pack(anchor="w")

        tk.Label(
            voice_tip,
            text='Comece qualquer fala dizendo: "Modo prompt, crie um aplicativo de..."\nO NexFlow detecta a frase "Modo prompt" e gera o prompt estruturado na hora!',
            font=("Segoe UI", 8),
            fg=self.CREAM,
            bg="#261C17",
            justify="left",
        ).pack(anchor="w", pady=(3, 0))

        self.btn_toggle_prompt_mode = tk.Button(
            pcard,
            text="",
            font=("Segoe UI Semibold", 10),
            bd=0,
            pady=10,
            cursor="hand2",
            command=self._toggle_continuous_prompt_mode,
        )
        self.btn_toggle_prompt_mode.pack(fill="x", pady=(0, 14))

        tk.Label(
            pcard,
            text="ESTILO DE ESTRUTURAÇÃO DO PROMPT:",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(0, 6))

        self.prompt_style_map = {
            "Prompt Mestre Geral (Objetivo + Papel + Requisitos + Formato)": "general",
            "Engenharia de Código & UI/UX (Arquitetura + Regras Técnicas)": "code",
            "Direção Criativa, Copywriting & Vídeo/Imagem IA": "creative",
        }
        inv_pstyle = {v: k for k, v in self.prompt_style_map.items()}
        self.cmb_prompt_style = ttk.Combobox(
            pcard, values=list(self.prompt_style_map.keys()), state="readonly", style="Nex.TCombobox"
        )
        self.cmb_prompt_style.set(
            inv_pstyle.get(self.config.get("prompt_style", "general"), list(self.prompt_style_map.keys())[0])
        )
        self.cmb_prompt_style.pack(fill="x", ipady=3)
        self.cmb_prompt_style.bind("<<ComboboxSelected>>", self._on_prompt_style_changed)

    def _toggle_continuous_prompt_mode(self) -> None:
        is_currently_prompt = self.config.get("cleanup_level") == "prompt_mode"
        self.config["cleanup_level"] = "smart_ai" if is_currently_prompt else "prompt_mode"
        save_config(self.config)
        self._refresh_prompt_tab_state()
        self._sync_pill_preferences()

    def _refresh_prompt_tab_state(self) -> None:
        is_pm = self.config.get("cleanup_level") == "prompt_mode"
        if is_pm:
            self.btn_toggle_prompt_mode.configure(
                text="🔥 MODO PROMPT CONTÍNUO ATIVO (Clique p/ voltar ao Ditado Normal)",
                bg=self.ACCENT,
                fg="#FFFFFF",
                activebackground=self.ACCENT_HOVER,
            )
        else:
            self.btn_toggle_prompt_mode.configure(
                text="🎯 Ativar Modo Prompt Contínuo (Para todas as falas)",
                bg=self.BG_INPUT,
                fg=self.CREAM,
                activebackground=self.ACCENT,
            )

    def _on_prompt_style_changed(self, event=None) -> None:
        self.config["prompt_style"] = self.prompt_style_map.get(self.cmb_prompt_style.get(), "general")
        save_config(self.config)

    # ==================================================================
    # ABA 3: GRAVAÇÕES DE ÁUDIO (ALT + A)
    # ==================================================================
    def _build_tab_audios(self) -> None:
        self.tab_audios = tk.Frame(self.content_area, bg=self.BG_MAIN)

        acard = tk.Frame(
            self.tab_audios, bg=self.BG_CARD, padx=18, pady=16, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        acard.pack(fill="both", expand=True)

        tk.Label(
            acard,
            text="🎧 Gravador Studio 48 kHz (Alt + A)",
            font=("Segoe UI Semibold", 11),
            fg=self.CREAM,
            bg=self.BG_CARD,
        ).pack(anchor="w")

        self.lbl_audio_folder_info = tk.Label(
            acard,
            text=f"Pasta atual: {self._audio_rec_folder}",
            font=("Segoe UI", 8),
            fg=self.TEXT_SECONDARY,
            bg=self.BG_CARD,
            justify="left",
        )
        self.lbl_audio_folder_info.pack(anchor="w", pady=(4, 6))

        self.lbl_audio_save_status = tk.Label(
            acard,
            text="● Pronto para gravar em WAV 48 kHz (Clique em 'Gravar' ou aperte Alt + A)",
            font=("Segoe UI Semibold", 8),
            fg=self.ACCENT,
            bg="#261C17",
            padx=10,
            pady=5,
            anchor="w",
        )
        self.lbl_audio_save_status.pack(fill="x", pady=(0, 10))

        arow = tk.Frame(acard, bg=self.BG_CARD)
        arow.pack(fill="x", pady=(0, 12))

        tk.Button(
            arow,
            text="📁 Abrir Pasta de Gravações",
            font=("Segoe UI Semibold", 9),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.BORDER_COL,
            bd=0,
            padx=12,
            pady=8,
            cursor="hand2",
            command=self._open_audios_folder,
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        tk.Button(
            arow,
            text="📂 Mudar Pasta...",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.TEXT_SECONDARY,
            activebackground=self.BORDER_COL,
            bd=0,
            padx=10,
            pady=8,
            cursor="hand2",
            command=self._choose_audios_folder,
        ).pack(side="left", padx=(0, 6))

        self.btn_rec_audio_ui = tk.Button(
            arow,
            text="⏺ Gravar (Alt + A)",
            font=("Segoe UI Semibold", 9),
            bg=self.ACCENT,
            fg="#FFFFFF",
            activebackground=self.ACCENT_HOVER,
            bd=0,
            padx=14,
            pady=8,
            cursor="hand2",
            command=self._on_toggle_audio_recording,
        )
        self.btn_rec_audio_ui.pack(side="right")

        tk.Label(
            acard,
            text="ÚLTIMOS ÁUDIOS GRAVADOS (Duplo clique para abrir a pasta):",
            font=("Segoe UI Semibold", 8),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(0, 4))

        self.lst_audios = tk.Listbox(
            acard,
            bg=self.BG_INPUT,
            fg=self.CREAM,
            selectbackground=self.ACCENT,
            selectforeground="#FFFFFF",
            relief="flat",
            font=("Consolas", 8),
            bd=0,
            highlightthickness=0,
        )
        self.lst_audios.pack(fill="both", expand=True)
        self.lst_audios.bind("<Double-Button-1>", lambda e: self._open_audios_folder())

    def _refresh_audio_list(self) -> None:
        if not hasattr(self, "lst_audios"):
            return
        self.lst_audios.delete(0, "end")
        self.audio_history = load_audio_history()
        if not self.audio_history:
            self.lst_audios.insert("end", "  Nenhuma gravação ainda. Pressione Alt + A para gravar!")
            return
        for item in self.audio_history[:20]:
            fn = item.get("filename", "")
            dur = item.get("duration_s", 0)
            ts = item.get("timestamp", "")
            self.lst_audios.insert("end", f" 🎙️ {fn}  ({dur}s) — {ts}")

    # ==================================================================
    # ABA 4: ⚙️ CONFIGURAÇÕES COMPLETAS (Teclas, Pasta de Áudio, Modelos e APIs)
    # ==================================================================
    def _build_tab_settings(self) -> None:
        self.tab_settings = tk.Frame(self.content_area, bg=self.BG_MAIN)

        # 1. TECLA DE ATALHO & MICROFONE
        card_hk = tk.Frame(
            self.tab_settings, bg=self.BG_CARD, padx=14, pady=10, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_hk.pack(fill="x", pady=(0, 8))

        tk.Label(card_hk, text="⌨️ TECLA DE ATALHO & MICROFONE", font=("Segoe UI Semibold", 8), fg=self.ACCENT, bg=self.BG_CARD).pack(anchor="w", pady=(0, 6))

        hk_row = tk.Frame(card_hk, bg=self.BG_CARD)
        hk_row.pack(fill="x", pady=(0, 6))

        tk.Label(hk_row, text="Atalho de Voz:", font=("Segoe UI", 8), fg=self.CREAM, bg=self.BG_CARD, width=14, anchor="w").pack(side="left")
        preset_labels = [p["label"] for p in HOTKEY_PRESETS]
        self.cmb_hotkey = ttk.Combobox(hk_row, values=preset_labels, state="readonly", style="Nex.TCombobox")
        current_codes = self.config.get("hotkey_codes", [0x11])
        matched_preset = next(
            (p["label"] for p in HOTKEY_PRESETS if p["codes"] == current_codes),
            self.config.get("hotkey_label", "Control (Ctrl)"),
        )
        self.cmb_hotkey.set(matched_preset)
        self.cmb_hotkey.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.cmb_hotkey.bind("<<ComboboxSelected>>", self._on_preset_hotkey_selected)

        self.btn_record_hk = tk.Button(
            hk_row,
            text="⏺ Gravar Tecla",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.ACCENT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._start_custom_hotkey_capture,
        )
        self.btn_record_hk.pack(side="right")

        mic_row = tk.Frame(card_hk, bg=self.BG_CARD)
        mic_row.pack(fill="x")
        tk.Label(mic_row, text="Microfone:", font=("Segoe UI", 8), fg=self.CREAM, bg=self.BG_CARD, width=14, anchor="w").pack(side="left")
        mic_names = [m["name"] for m in self.mics]
        self.cmb_mic = ttk.Combobox(mic_row, values=mic_names, state="readonly", style="Nex.TCombobox")
        cur_mic_id = self.config.get("mic_device_id", -1)
        cur_mic_label = next((m["name"] for m in self.mics if m["id"] == cur_mic_id), mic_names[0] if mic_names else "Padrão")
        self.cmb_mic.set(cur_mic_label)
        self.cmb_mic.pack(side="left", fill="x", expand=True)
        self.cmb_mic.bind("<<ComboboxSelected>>", self._on_mic_selected)

        # NEXNOTE (ALT + N): o ditado vira nota na sua conta
        card_nn = tk.Frame(
            self.tab_settings, bg=self.BG_CARD, padx=14, pady=8, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_nn.pack(fill="x", pady=(0, 8))
        tk.Label(card_nn, text="📝 NEXNOTE · ALT + N SALVA O QUE VOCÊ FALAR COMO NOTA", font=("Segoe UI Semibold", 8), fg=self.ACCENT, bg=self.BG_CARD).pack(anchor="w", pady=(0, 4))
        nn_row = tk.Frame(card_nn, bg=self.BG_CARD)
        nn_row.pack(fill="x")
        self.lbl_nexnote_status = tk.Label(nn_row, text="", font=("Segoe UI", 8), fg=self.CREAM, bg=self.BG_CARD, anchor="w")
        self.lbl_nexnote_status.pack(side="left", fill="x", expand=True)
        self.btn_nexnote = tk.Button(
            nn_row,
            text="Conectar",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.ACCENT,
            activebackground=self.ACCENT,
            bd=0,
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._on_nexnote_button,
        )
        self.btn_nexnote.pack(side="right")
        self._refresh_nexnote_card()

        # 2. PASTA DE DESTINO DOS ÁUDIOS (ALT + A)
        card_folder = tk.Frame(
            self.tab_settings, bg=self.BG_CARD, padx=14, pady=10, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_folder.pack(fill="x", pady=(0, 8))

        tk.Label(card_folder, text="📂 LOCAL DE DESTINO DOS ÁUDIOS GRAVADOS (ALT + A)", font=("Segoe UI Semibold", 8), fg=self.ACCENT, bg=self.BG_CARD).pack(anchor="w", pady=(0, 6))

        frow = tk.Frame(card_folder, bg=self.BG_CARD)
        frow.pack(fill="x")

        self.ent_audio_folder = tk.Entry(frow, bg=self.BG_INPUT, fg=self.CREAM, insertbackground=self.ACCENT, relief="flat", font=("Consolas", 8))
        self.ent_audio_folder.insert(0, str(self._audio_rec_folder))
        self.ent_audio_folder.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))

        tk.Button(
            frow,
            text="📂 Escolher Pasta...",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.CREAM,
            activebackground=self.ACCENT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._choose_audios_folder,
        ).pack(side="left", padx=(0, 4))

        tk.Button(
            frow,
            text="📁 Abrir",
            font=("Segoe UI Semibold", 8),
            bg=self.BG_INPUT,
            fg=self.ACCENT,
            bd=0,
            padx=8,
            pady=4,
            cursor="hand2",
            command=self._open_audios_folder,
        ).pack(side="right")

        # 3. SELEÇÃO DE MODELOS & CHAVES DE API
        card_api = tk.Frame(
            self.tab_settings, bg=self.BG_CARD, padx=14, pady=10, highlightthickness=1, highlightbackground=self.BORDER_COL
        )
        card_api.pack(fill="both", expand=True)

        tk.Label(
            card_api,
            text="🧠 MODELOS DE IA & CHAVES DE API (OpenRouter Free + DeepSeek + Gemini + ChatGPT)",
            font=("Segoe UI Semibold", 8),
            fg=self.ACCENT,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(0, 6))

        # Seletor de Estratégia / Modelo
        m_row = tk.Frame(card_api, bg=self.BG_CARD)
        m_row.pack(fill="x", pady=(0, 4))
        tk.Label(m_row, text="Modo de IA:", font=("Segoe UI", 8), fg=self.CREAM, bg=self.BG_CARD, width=16, anchor="w").pack(side="left")

        self.route_pref_map = {
            "🔄 Intercalar Gratuitos (OpenRouter Free + Groq) -> Fallback Robustos": "auto_rotate",
            "🆓 Apenas Modelos Gratuitos (OpenRouter :free + Groq Cloud)": "free_only",
            "🧠 Priorizar DeepSeek V3 (deepseek-chat)": "deepseek_first",
            "✨ Priorizar Google Gemini (gemini-2.5-flash)": "gemini_first",
            "🤖 Priorizar OpenAI ChatGPT (gpt-4o-mini)": "openai_first",
        }
        inv_route = {v: k for k, v in self.route_pref_map.items()}
        self.cmb_route_pref = ttk.Combobox(m_row, values=list(self.route_pref_map.keys()), state="readonly", style="Nex.TCombobox")
        self.cmb_route_pref.set(inv_route.get(self.config.get("preferred_ai_route", "auto_rotate"), list(self.route_pref_map.keys())[0]))
        self.cmb_route_pref.pack(side="left", fill="x", expand=True)

        # Seletor de Modelo Gratuito OpenRouter
        or_row = tk.Frame(card_api, bg=self.BG_CARD)
        or_row.pack(fill="x", pady=(0, 6))
        tk.Label(or_row, text="Modelo OpenRouter:", font=("Segoe UI", 8), fg=self.CREAM, bg=self.BG_CARD, width=16, anchor="w").pack(side="left")
        or_choices = ["auto (Intercalar Todos os Gratuitos :free)"] + OPENROUTER_FREE_MODELS
        self.cmb_or_model = ttk.Combobox(or_row, values=or_choices, state="readonly", style="Nex.TCombobox")
        cur_orm = self.config.get("preferred_openrouter_model", "auto")
        self.cmb_or_model.set(or_choices[0] if cur_orm == "auto" else cur_orm)
        self.cmb_or_model.pack(side="left", fill="x", expand=True)

        self._api_entries: Dict[str, tk.Entry] = {}
        api_fields = [
            ("openrouter_api_key", "OpenRouter API (:free)", "https://openrouter.ai/keys"),
            ("groq_api_key", "Groq Cloud (Whisper Voz)", "https://console.groq.com/keys"),
            ("deepseek_api_key", "DeepSeek API (V3)", "https://platform.deepseek.com/api_keys"),
            ("gemini_api_key", "Google Gemini API", "https://aistudio.google.com/app/apikey"),
            ("openai_api_key", "OpenAI (ChatGPT) API", "https://platform.openai.com/api-keys"),
        ]

        for cfg_key, label_txt, url_link in api_fields:
            r = tk.Frame(card_api, bg=self.BG_CARD)
            r.pack(fill="x", pady=1)
            lbl = tk.Label(r, text=label_txt, font=("Segoe UI", 8), fg=self.TEXT_SECONDARY, bg=self.BG_CARD, width=22, anchor="w", cursor="hand2")
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda e, u=url_link: webbrowser.open(u))
            ent = tk.Entry(r, bg=self.BG_INPUT, fg=self.CREAM, insertbackground=self.ACCENT, relief="flat", font=("Consolas", 8), show="•")
            ent.insert(0, self.config.get(cfg_key, ""))
            ent.pack(side="left", fill="x", expand=True, ipady=2)
            self._api_entries[cfg_key] = ent

        self.lbl_router_active = tk.Label(
            card_api, text="", font=("Segoe UI", 7), fg=self.TEXT_SECONDARY, bg=self.BG_CARD, anchor="w"
        )
        self.lbl_router_active.pack(fill="x", pady=(4, 4))

        self.btn_save_apis = tk.Button(
            card_api,
            text="💾 Salvar Todas as Configurações",
            font=("Segoe UI Semibold", 9),
            bg=self.ACCENT,
            fg="#FFFFFF",
            activebackground=self.ACCENT_HOVER,
            bd=0,
            pady=6,
            cursor="hand2",
            command=self._save_all_settings,
        )
        self.btn_save_apis.pack(fill="x")

    def _on_mic_selected(self, event=None) -> None:
        sel_name = self.cmb_mic.get()
        for m in self.mics:
            if m["name"] == sel_name:
                self.config["mic_device_id"] = m["id"]
                self.config["mic_device_name"] = m["name"]
                save_config(self.config)
                break

    def _choose_audios_folder(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self.root,
            initialdir=str(self._audio_rec_folder),
            title="Escolher Pasta para Salvar Gravações de Áudio (Alt + A)",
        )
        if chosen:
            p = Path(chosen)
            try:
                p.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            self._audio_rec_folder = p
            self.config["audio_recorder_folder"] = str(p)
            save_config(self.config)
            if hasattr(self, "ent_audio_folder"):
                self.ent_audio_folder.delete(0, "end")
                self.ent_audio_folder.insert(0, str(p))
            if hasattr(self, "lbl_audio_folder_info"):
                self.lbl_audio_folder_info.configure(text=f"Pasta atual: {self._audio_rec_folder}")

    def _save_all_settings(self) -> None:
        for cfg_key, ent in self._api_entries.items():
            self.config[cfg_key] = ent.get().strip()

        if hasattr(self, "ent_audio_folder"):
            folder_str = self.ent_audio_folder.get().strip()
            if folder_str:
                p = Path(folder_str)
                try:
                    p.mkdir(parents=True, exist_ok=True)
                    self._audio_rec_folder = p
                    self.config["audio_recorder_folder"] = str(p)
                    if hasattr(self, "lbl_audio_folder_info"):
                        self.lbl_audio_folder_info.configure(text=f"Pasta atual: {self._audio_rec_folder}")
                except Exception:
                    pass

        self.config["preferred_ai_route"] = self.route_pref_map.get(self.cmb_route_pref.get(), "auto_rotate")
        sel_orm = self.cmb_or_model.get()
        self.config["preferred_openrouter_model"] = "auto" if sel_orm.startswith("auto") else sel_orm

        self._on_mic_selected()
        save_config(self.config)
        self._refresh_router_status_label()
        self.btn_save_apis.configure(text="✓ Configurações Salvas com Sucesso!")
        self.root.after(1400, lambda: self.btn_save_apis.configure(text="💾 Salvar Todas as Configurações"))

    def _refresh_router_status_label(self) -> None:
        if not hasattr(self, "lbl_router_active"):
            return
        active = []
        if self.config.get("openrouter_api_key"):
            active.append("OpenRouter Free")
        if self.config.get("groq_api_key"):
            active.append("Groq Free")
        if self.config.get("deepseek_api_key"):
            active.append("DeepSeek V3")
        if self.config.get("gemini_api_key"):
            active.append("Gemini 2.5")
        if self.config.get("openai_api_key"):
            active.append("ChatGPT")
        summary = " → ".join(active) if active else "Apenas GPU Local Offline configurada"
        self.lbl_router_active.configure(text=f"Fila ativa: {summary}")

    def _copy_preview_text(self) -> None:
        txt = self.txt_preview.get("1.0", "end").strip()
        if txt:
            set_clipboard_text(txt)
            self.pill.set_state("done", "✓ Copiado", auto_revert_s=0.9)

    def _on_preset_hotkey_selected(self, event=None) -> None:
        sel_label = self.cmb_hotkey.get()
        matched = next((p for p in HOTKEY_PRESETS if p["label"] == sel_label), None)
        if matched:
            self.config["hotkey_codes"] = list(matched["codes"])
            self.config["hotkey_label"] = matched["label"]
            save_config(self.config)
            self._sync_pill_preferences()

    def _start_custom_hotkey_capture(self) -> None:
        self.btn_record_hk.configure(text="Aperte a tecla...", bg=self.ACCENT, fg="#FFFFFF")
        self.root.update_idletasks()

        def _bg():
            codes, label = capture_custom_hotkey(timeout_s=5.0)
            def _done():
                self.btn_record_hk.configure(text="⏺ Gravar Tecla", bg=self.BG_INPUT, fg=self.CREAM)
                if codes and label:
                    self.config["hotkey_codes"] = codes
                    self.config["hotkey_label"] = label
                    self.cmb_hotkey.set(label)
                    save_config(self.config)
                    self._sync_pill_preferences()
            self.root.after(0, _done)
        threading.Thread(target=_bg, daemon=True).start()

    def _tick_dashboard_visualizer(self) -> None:
        try:
            if self.root.winfo_viewable() and hasattr(self, "cv_live_wave"):
                self.cv_live_wave.delete("all")
                bars = self.recorder.waveform_bars
                lvl = self.recorder.current_level
                is_rec = self.recorder.is_recording
                is_speaking = is_rec and lvl > 0.06
                h = 18
                cy = h // 2
                for i in range(9):
                    val = bars[i] if (is_speaking and i < len(bars)) else 0.10
                    bh = max(3, int(val * 16))
                    bx = 8 + i * 7
                    col = self.ACCENT if is_speaking else (self.CREAM if is_rec else self.BORDER_COL)
                    self.cv_live_wave.create_line(
                        bx, cy - bh // 2, bx, cy + bh // 2, fill=col, width=3, capstyle="round"
                    )
                if is_rec:
                    dur = self.recorder.get_duration()
                    if getattr(self, "_is_recording_audio", False):
                        self.lbl_status_pill.configure(text=f"🔴 Gravando Áudio ({dur:.1f}s)", fg=self.DANGER)
                        if hasattr(self, "btn_rec_audio_ui"):
                            self.btn_rec_audio_ui.configure(text=f"⏹ Parar e Salvar ({int(dur)}s)", bg=self.DANGER)
                        if hasattr(self, "lbl_audio_save_status"):
                            self.lbl_audio_save_status.configure(
                                text=f"🔴 GRAVANDO ÁUDIO ({dur:.1f}s)... Clique em '⏹ Parar e Salvar' (ou Alt+A) para salvar na pasta!",
                                fg="#FFFFFF",
                                bg="#7F1D1D",
                            )
                    else:
                        mode_tag = "Prompt" if self.config.get("cleanup_level") == "prompt_mode" else "Ouvindo"
                        self.lbl_status_pill.configure(text=f"● {mode_tag} ({dur:.1f}s)", fg=self.ACCENT)
                elif self._is_processing:
                    self.lbl_status_pill.configure(text="● Processando IA...", fg=self.CREAM)
                else:
                    hk = self.config.get("hotkey_label", "Control (Ctrl)")
                    if self.config.get("cleanup_level") == "prompt_mode":
                        self.lbl_status_pill.configure(text=f"🎯 Modo Prompt ({hk})", fg=self.ACCENT)
                    else:
                        self.lbl_status_pill.configure(text=f"● Pronto ({hk})", fg=self.CREAM)
        except Exception:
            pass
        delay = 25 if (self.recorder.is_recording or self._is_processing) else 140
        self.root.after(delay, self._tick_dashboard_visualizer)

    def _on_master_toggle(self, enabled: bool) -> None:
        self.config["tool_enabled"] = enabled
        save_config(self.config)
        play_sound_cue("enable_tool" if enabled else "disable_tool", enabled=self.config.get("sound_feedback", True))

        def _ui():
            self._sync_pill_preferences()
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

    # --- FLUXO DE GRAVAÇÃO E TRANSCRIÇÃO (DITADO & MODO PROMPT) ---
    def _on_hotkey_start(self, submode: str) -> None:
        # Se estiver gravando áudio Studio (Alt+A / botão Gravar), apertar Control finaliza e salva o áudio!
        if getattr(self, "_is_recording_audio", False):
            self.hotkey_listener.notify_recording_stopped_externally()
            if self.recorder.get_duration() > 0.45:
                self._stop_audio_file_recording()
            return
        if self._note_mode:
            self.hotkey_listener.notify_recording_stopped_externally()
            if self.recorder.get_duration() > 0.45:
                self._finish_note_recording()
            return
        if not is_activated():
            self.hotkey_listener.notify_recording_stopped_externally()
            self.root.after(0, self.show_activation_dialog)
            return
        if self._is_processing:
            # Se o usuário apertar Control enquanto a transcrição anterior ainda está finalizando,
            # reseta a flag para permitir o novo uso imediatamente sem travar o estado!
            self.hotkey_listener.notify_recording_stopped_externally()
            return
        self._target_hwnd = get_foreground_window()
        mic_id = self.config.get("mic_device_id", -1)
        self.recorder.start(device_id=mic_id, allow_auto_silence_stop=(submode != "hold"), sample_rate=16000)
        play_sound_cue("start", enabled=self.config.get("sound_feedback", True))

        pill_state = "recording_locked" if submode == "toggle" else "recording_hold"
        self.root.after(0, lambda: self.pill.set_state(pill_state))

    def _on_hotkey_locked(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            return
        self.recorder.auto_stop_on_silence = True
        self.root.after(0, lambda: self.pill.set_state("recording_locked"))

    def _on_hotkey_cancel(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self._cancel_audio_file_recording()
            return
        if self._note_mode:
            self._cancel_note_recording()
            return
        self.recorder.cancel()
        play_sound_cue("cancel", enabled=self.config.get("sound_feedback", True))
        self.root.after(0, lambda: self.pill.set_state("cancelled", "✕ Cancelado", auto_revert_s=0.9))

    def _on_hotkey_silent_abort(self) -> None:
        if getattr(self, "_is_recording_audio", False) or self._note_mode:
            return
        self.recorder.cancel()
        self.root.after(0, lambda: self.pill.set_state("idle"))

    def _trigger_stop_from_ui(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self._stop_audio_file_recording()
            return
        if self._note_mode:
            self._finish_note_recording()
            return
        self.hotkey_listener.notify_recording_stopped_externally()
        self._on_hotkey_stop()

    def _trigger_cancel_from_ui(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self._cancel_audio_file_recording()
            return
        if self._note_mode:
            self._cancel_note_recording()
            return
        self.hotkey_listener.notify_recording_stopped_externally()
        self._on_hotkey_cancel()

    def _on_hotkey_stop(self) -> None:
        if getattr(self, "_is_recording_audio", False):
            self.hotkey_listener.notify_recording_stopped_externally()
            if self.recorder.get_duration() > 0.45:
                self._stop_audio_file_recording()
            return
        if self._note_mode:
            self.hotkey_listener.notify_recording_stopped_externally()
            if self.recorder.get_duration() > 0.45:
                self._finish_note_recording()
            return
        if not self.recorder.is_recording or self._is_processing:
            self.hotkey_listener.notify_recording_stopped_externally()
            return

        self.hotkey_listener.notify_recording_stopped_externally()
        self._is_processing = True
        play_sound_cue("stop", enabled=self.config.get("sound_feedback", True))
        audio_f32, wav_bytes, duration_s = self.recorder.stop()

        self.root.after(0, lambda: self.pill.set_state("processing", "Processando..."))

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

                def _upd_ui():
                    self.pill.set_state("done", f"✓ ({elapsed:.1f}s)", auto_revert_s=0.9)
                    if hasattr(self, "txt_preview"):
                        self.txt_preview.delete("1.0", "end")
                        self.txt_preview.insert("1.0", final_text)

                self.root.after(0, _upd_ui)
            except Exception as e:
                print(f"[App] Erro na transcrição: {e}")
                self.root.after(0, lambda: self.pill.set_state("cancelled", "Erro", auto_revert_s=1.4))
            finally:
                self._is_processing = False

        threading.Thread(target=_worker, daemon=True).start()

    # --- NOTA NO NEXNOTE (ALT + N) ---
    def _on_toggle_note_recording(self) -> None:
        if not is_activated():
            self.root.after(0, self.show_activation_dialog)
            return
        if self._note_mode:
            self._finish_note_recording()
            return
        if getattr(self, "_is_recording_audio", False) or self._is_processing or self.recorder.is_recording:
            return
        if not nexnote_bridge.is_connected(self.config):
            def _ask_login():
                self.pill.set_state("cancelled", "Conecte o NexNote", auto_revert_s=1.8)
                self.show_main_window()
                self._switch_tab("settings")
            self.root.after(0, _ask_login)
            return

        self._note_mode = True
        mic_id = self.config.get("mic_device_id", -1)
        self.recorder.start(device_id=mic_id, allow_auto_silence_stop=False, sample_rate=16000)
        play_sound_cue("start", enabled=self.config.get("sound_feedback", True))
        self.root.after(0, lambda: self.pill.set_state("recording_locked", "Nota"))

    def _cancel_note_recording(self) -> None:
        self._note_mode = False
        self.recorder.cancel()
        play_sound_cue("cancel", enabled=self.config.get("sound_feedback", True))
        self.root.after(0, lambda: self.pill.set_state("cancelled", "✕ Cancelado", auto_revert_s=0.9))

    def _finish_note_recording(self) -> None:
        if not self._note_mode or not self.recorder.is_recording or self._is_processing:
            return
        self._note_mode = False
        self._is_processing = True
        play_sound_cue("stop", enabled=self.config.get("sound_feedback", True))
        audio_f32, wav_bytes, duration_s = self.recorder.stop()
        self.root.after(0, lambda: self.pill.set_state("processing", "Salvando nota..."))

        # A nota é o que você falou, limpo; o Modo Prompt não se aplica aqui.
        note_config = dict(self.config)
        if note_config.get("cleanup_level") == "prompt_mode":
            note_config["cleanup_level"] = "smart_ai"

        def _worker():
            try:
                raw_text, final_text, engine_used = self.transcriber.process_audio(
                    audio_float32=audio_f32,
                    wav_bytes=wav_bytes,
                    duration_s=duration_s,
                    config=note_config,
                    on_stage=lambda st: self.root.after(0, lambda: self.pill.set_state("processing", st)),
                )
                if not final_text:
                    self.root.after(0, lambda: self.pill.set_state("cancelled", "Sem fala", auto_revert_s=0.9))
                    return

                status, msg = nexnote_bridge.save_note(final_text, duration_s, self.config)
                self.history = add_history_entry(raw_text, final_text, duration_s, engine_used)
                if status == "sent":
                    play_sound_cue("done", enabled=self.config.get("sound_feedback", True))

                def _upd_ui():
                    if status == "sent":
                        self.pill.set_state("done", msg, auto_revert_s=1.4)
                    else:
                        self.pill.set_state("cancelled", msg, auto_revert_s=2.2)
                    if hasattr(self, "txt_preview"):
                        self.txt_preview.delete("1.0", "end")
                        self.txt_preview.insert("1.0", final_text)
                    self._refresh_nexnote_card()

                self.root.after(0, _upd_ui)
            except Exception as e:
                print(f"[NexNote] Erro ao salvar a nota: {e}")
                self.root.after(0, lambda: self.pill.set_state("cancelled", "Erro", auto_revert_s=1.4))
            finally:
                self._is_processing = False

        threading.Thread(target=_worker, daemon=True).start()

    def _flush_nexnote_outbox(self) -> None:
        try:
            sent = nexnote_bridge.flush_outbox(self.config)
            if sent:
                print(f"[NexNote] {sent} nota(s) da fila enviadas.")
        except Exception as e:
            print(f"[NexNote] Fila: {e}")
        self.root.after(0, self._refresh_nexnote_card)

    def _refresh_nexnote_card(self) -> None:
        if not hasattr(self, "lbl_nexnote_status"):
            return
        if nexnote_bridge.is_connected(self.config):
            txt = f"Conectado: {self.config.get('nexnote_email', '')}"
            btn = "Sair"
        else:
            txt = "Desconectado. Entre com a conta do NexNote."
            btn = "Conectar"
        pending = nexnote_bridge.pending_count()
        if pending:
            txt += f"  ·  {pending} na fila"
        self.lbl_nexnote_status.configure(text=txt)
        self.btn_nexnote.configure(text=btn)

    def _on_nexnote_button(self) -> None:
        if nexnote_bridge.is_connected(self.config):
            def _bg_logout():
                nexnote_bridge.logout(self.config)
                save_config(self.config)
                self.root.after(0, self._refresh_nexnote_card)
            threading.Thread(target=_bg_logout, daemon=True).start()
            return

        def _on_logged_in():
            save_config(self.config)
            self._refresh_nexnote_card()
            threading.Thread(target=self._flush_nexnote_outbox, daemon=True).start()

        open_nexnote_login(self.root, self.config, on_success=_on_logged_in, palette=self)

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
        if not getattr(self, "_is_recording_audio", False):
            return

        self._is_recording_audio = False
        self.root.after(0, lambda: self._update_audio_btn_text(False))

        if not self.recorder.is_recording:
            return

        play_sound_cue("stop", enabled=self.config.get("sound_feedback", True))

        audio_f32, wav_bytes, duration_s = self.recorder.stop()
        if duration_s < 0.25 or not wav_bytes:
            def _short_ui():
                self.pill.set_state("cancelled", "Muito curto", auto_revert_s=1.0)
                if hasattr(self, "lbl_audio_save_status"):
                    self.lbl_audio_save_status.configure(
                        text="⚠️ Gravação muito curta (< 0.3s) descartada.", fg=self.DANGER, bg="#261C17"
                    )
            self.root.after(0, _short_ui)
            return

        dest_folder = self._audio_rec_folder
        try:
            dest_folder.mkdir(parents=True, exist_ok=True)
            timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
            filename = f"Gravacao_{timestamp}.wav"
            out_file = dest_folder / filename
            out_file.write_bytes(wav_bytes)
            self._last_saved_audio_path = out_file

            add_audio_recording_entry(filename=filename, filepath=str(out_file), duration_s=duration_s, size_bytes=len(wav_bytes))
            self.config["stats_audio_recordings_count"] = self.config.get("stats_audio_recordings_count", 0) + 1
            save_config(self.config)

            play_sound_cue("done", enabled=self.config.get("sound_feedback", True))

            def _saved_ui():
                self.pill.set_state("done", "✓ Áudio Salvo!", auto_revert_s=1.8)
                self._refresh_audio_list()
                if hasattr(self, "lst_audios") and self.lst_audios.size() > 0:
                    self.lst_audios.selection_clear(0, "end")
                    self.lst_audios.selection_set(0)
                if hasattr(self, "lbl_audio_save_status"):
                    self.lbl_audio_save_status.configure(
                        text=f"✓ Salvo na pasta: {filename} ({duration_s:.1f}s)",
                        fg="#34D399",
                        bg="#064E3B",
                    )

            self.root.after(0, _saved_ui)
        except Exception as e:
            print(f"[Studio] Erro ao gravar: {e}")
            self.root.after(0, lambda: self.pill.set_state("cancelled", "Erro ao salvar", auto_revert_s=1.5))

    def _cancel_audio_file_recording(self) -> None:
        self._is_recording_audio = False
        self.recorder.cancel()
        self.root.after(0, lambda: self._update_audio_btn_text(False))
        play_sound_cue("cancel", enabled=self.config.get("sound_feedback", True))
        def _canc_ui():
            self.pill.set_state("cancelled", "✕ Descartado", auto_revert_s=1.0)
            if hasattr(self, "lbl_audio_save_status"):
                self.lbl_audio_save_status.configure(
                    text="● Gravação cancelada. Pronto para gravar.", fg=self.TEXT_SECONDARY, bg="#261C17"
                )
        self.root.after(0, _canc_ui)

    def _open_audios_folder(self) -> None:
        try:
            # Se o usuário clicar em "Abrir Pasta de Gravações" enquanto ainda estava gravando,
            # finaliza e salva o arquivo em disco PRIMEIRO para que ele já apareça na pasta!
            if getattr(self, "_is_recording_audio", False) and self.recorder.is_recording:
                self._stop_audio_file_recording()

            self._audio_rec_folder.mkdir(parents=True, exist_ok=True)

            # Localiza o áudio selecionado na lista ou o último áudio gravado para destacá-lo no Explorer
            target_file = getattr(self, "_last_saved_audio_path", None)
            if hasattr(self, "lst_audios"):
                sel = self.lst_audios.curselection()
                if sel and self.audio_history and sel[0] < len(self.audio_history):
                    cand = Path(self.audio_history[sel[0]].get("filepath", ""))
                    if cand.exists():
                        target_file = cand

            if (not target_file or not Path(target_file).exists()) and self.audio_history:
                cand = Path(self.audio_history[0].get("filepath", ""))
                if cand.exists():
                    target_file = cand

            if is_windows() and target_file and Path(target_file).exists():
                import subprocess
                subprocess.Popen(["explorer.exe", f"/select,{Path(target_file)}"])
                return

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
