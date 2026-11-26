import ctypes
from ctypes import wintypes
import math
import os
import time
import tkinter as tk
from typing import Callable, List, Optional, Tuple
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk

from platform_adapter import apply_pill_window_styles, is_windows
from config import get_resource_path

TRANSPARENT_KEY = "#010101"

if is_windows():
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_byte),
            ("BlendFlags", ctypes.c_byte),
            ("SourceConstantAlpha", ctypes.c_byte),
            ("AlphaFormat", ctypes.c_byte),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]


def _lerp_color(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


class FloatingPillOverlay:
    """
    Pílula Flutuante Obsidian Glass Pro (60 FPS + True Per-Pixel Alpha DWM no Windows).
    - Acabamento translúcido multicamada com brilho especular, halo reativo à voz e ondas harmônicas fluidas.
    - Física de molas suaves na transição entre repouso e fala.
    - Configurada com WS_EX_NOACTIVATE para nunca roubar o foco do cursor.
    """

    def __init__(
        self,
        root: tk.Tk,
        get_waveform_bars: Callable[[], List[float]],
        get_recording_duration: Callable[[], float],
        on_open_settings: Callable[[], None],
        on_stop_clicked: Callable[[], None],
        on_cancel_clicked: Callable[[], None],
        on_position_changed: Callable[[int, int], None],
        initial_x: Optional[int] = None,
        initial_y: Optional[int] = None,
        hotkey_label: str = "Control (Ctrl)",
        visibility_mode: str = "always",
    ):
        self.root = root
        self.get_waveform_bars = get_waveform_bars
        self.get_recording_duration = get_recording_duration
        self.on_open_settings = on_open_settings
        self.on_stop_clicked = on_stop_clicked
        self.on_cancel_clicked = on_cancel_clicked
        self.on_position_changed = on_position_changed

        self.hotkey_label = hotkey_label
        self.visibility_mode = visibility_mode
        self.tool_enabled = True

        # Estados: "idle", "recording_hold", "recording_locked", "recording_audio", "processing", "done", "cancelled"
        self.state = "idle"
        self.status_text = ""
        self._anim_phase = 0.0
        self._state_until = 0.0

        # Variáveis de física de animação a 60 FPS
        self._expand_prog = 0.0       # 0.0 (idle compacto) -> 1.0 (gravando expandido)
        self._smooth_bars = [0.10] * 9
        self._voice_energy = 0.0
        self._ripple_phase = 0.0

        self.logo_img = None
        try:
            logo_p = get_resource_path(os.path.join("assets", "icon_32.png"))
            if logo_p.exists():
                self.logo_img = Image.open(str(logo_p)).convert("RGBA")
        except Exception as e:
            print(f"[Pill] Aviso ao carregar logo da pílula: {e}")

        self._timer_font = None
        try:
            self._timer_font = ImageFont.truetype("seguisb.ttf", 22)
        except Exception:
            try:
                self._timer_font = ImageFont.truetype("arialbd.ttf", 20)
            except Exception:
                self._timer_font = ImageFont.load_default()

        self.win = tk.Toplevel(self.root)
        self.win.withdraw()
        self.win.overrideredirect(True)

        # Dimensões com margem para o halo luminoso externo (True Alpha)
        self.width = 58
        self.height = 176
        self.canvas = tk.Canvas(
            self.win,
            width=self.width,
            height=self.height,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        default_x = screen_w - self.width - 20
        default_y = (screen_h - self.height) // 2

        self.pos_x = initial_x if initial_x is not None else default_x
        self.pos_y = initial_y if initial_y is not None else default_y
        self.pos_x = max(0, min(screen_w - self.width, self.pos_x))
        self.pos_y = max(0, min(screen_h - self.height, self.pos_y))

        self.win.geometry(f"{self.width}x{self.height}+{self.pos_x}+{self.pos_y}")

        self._drag_start_x = 0
        self._drag_start_y = 0
        self._dragged = False
        for widget in (self.win, self.canvas):
            widget.bind("<ButtonPress-1>", self._on_mouse_down)
            widget.bind("<B1-Motion>", self._on_mouse_drag)
            widget.bind("<ButtonRelease-1>", self._on_mouse_up)
            widget.bind("<ButtonRelease-3>", lambda e: self.on_open_settings())

        self._tk_img: Optional[ImageTk.PhotoImage] = None
        self._use_layered_dwm = False
        self._hwnd = 0

        self.win.update_idletasks()
        self._setup_window_layering()

        if self.visibility_mode == "always":
            self.win.deiconify()
            self._setup_window_layering()

        self._tick()

    def _setup_window_layering(self) -> None:
        if is_windows():
            try:
                self._hwnd = int(self.win.wm_frame(), 16) if self.win.wm_frame() != "0x0" else self.win.winfo_id()
                get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
                set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
                style = get_long(self._hwnd, -20)
                # WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
                new_style = style | 0x00080000 | 0x00000008 | 0x00000080 | 0x08000000
                set_long(self._hwnd, -20, new_style)
                self._use_layered_dwm = True
                return
            except Exception:
                self._use_layered_dwm = False

        try:
            apply_pill_window_styles(self.win, TRANSPARENT_KEY)
        except Exception:
            pass

    def _apply_non_activating(self) -> None:
        self._setup_window_layering()

    def update_preferences(self, hotkey_label: str, visibility_mode: str, tool_enabled: bool = True) -> None:
        self.hotkey_label = hotkey_label
        self.visibility_mode = visibility_mode
        self.tool_enabled = tool_enabled
        if self.state == "idle":
            if self.visibility_mode == "always":
                self.win.deiconify()
                self._apply_non_activating()
            else:
                self.win.withdraw()

    def set_state(self, state: str, status_text: str = "", auto_revert_s: float = 0.0) -> None:
        self.state = state
        self.status_text = status_text
        if auto_revert_s > 0:
            self._state_until = time.perf_counter() + auto_revert_s
        else:
            self._state_until = 0.0

        if state == "idle" and self.visibility_mode == "active_only":
            self.win.withdraw()
        else:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._apply_non_activating()

    def _on_mouse_down(self, event) -> None:
        self._drag_start_x = event.x_root - self.pos_x
        self._drag_start_y = event.y_root - self.pos_y
        self._dragged = False

    def _on_mouse_drag(self, event) -> None:
        new_x = event.x_root - self._drag_start_x
        new_y = event.y_root - self._drag_start_y
        if abs(new_x - self.pos_x) > 3 or abs(new_y - self.pos_y) > 3:
            self._dragged = True
            self.pos_x = new_x
            self.pos_y = new_y
            self.win.geometry(f"{self.width}x{self.height}+{self.pos_x}+{self.pos_y}")
            if self._use_layered_dwm:
                self._render_frame()

    def _on_mouse_up(self, event) -> None:
        if self._dragged:
            self.on_position_changed(self.pos_x, self.pos_y)
            return

        rel_y = event.y_root - self.pos_y
        if self.state in ("recording_hold", "recording_locked", "recording_audio"):
            if rel_y >= self.height - 38:
                self.on_cancel_clicked()
            else:
                self.on_stop_clicked()
        elif self.state == "idle":
            self.on_open_settings()

    def reset_position_to_center(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.pos_x = max(20, sw - self.width - 48)
        self.pos_y = max(40, (sh - self.height) // 2)
        self.win.geometry(f"{self.width}x{self.height}+{self.pos_x}+{self.pos_y}")
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        self._apply_non_activating()
        self.set_state("done", "✓ Pílula aqui!", auto_revert_s=1.8)
        self.on_position_changed(self.pos_x, self.pos_y)

    def _tick(self) -> None:
        now = time.perf_counter()
        if self._state_until > 0 and now >= self._state_until:
            self._state_until = 0.0
            self.set_state("idle")

        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_active = self.state != "idle"

        # Passo de fase ajustado para 60 FPS durante atividade
        self._anim_phase += 0.11 if is_active else 0.08

        # Interpolação elástica de expansão da cápsula
        target_expand = 1.0 if is_rec else (0.38 if self.state == "processing" else 0.0)
        self._expand_prog += (target_expand - self._expand_prog) * (0.28 if is_active else 0.18)

        # Física das barras de áudio em tempo real
        if is_rec:
            raw_bars = self.get_waveform_bars()
            n_bars = len(self._smooth_bars)
            energy_acc = 0.0
            for i in range(n_bars):
                rb = raw_bars[i] if i < len(raw_bars) else 0.08
                cur = self._smooth_bars[i]
                # Ataque veloz e decaimento sedoso
                if rb > cur:
                    self._smooth_bars[i] = cur + (rb - cur) * 0.68
                else:
                    self._smooth_bars[i] = cur + (rb - cur) * 0.24
                energy_acc += self._smooth_bars[i]
            avg_e = energy_acc / float(n_bars)
            self._voice_energy = self._voice_energy * 0.62 + avg_e * 0.38
            self._ripple_phase += 0.14 + self._voice_energy * 0.22
        else:
            self._voice_energy *= 0.82
            self._smooth_bars = [b * 0.80 + 0.08 * 0.20 for b in self._smooth_bars]

        if self.visibility_mode == "always" and not self.win.winfo_viewable():
            self.win.deiconify()
            self.win.lift()
            self.win.attributes("-topmost", True)
            self._apply_non_activating()

        if int(now * 10) % 30 == 0 and self.win.winfo_viewable():
            try:
                self.win.lift()
                self.win.attributes("-topmost", True)
            except Exception:
                pass

        if self.win.winfo_viewable():
            self._render_frame()

        # 16ms (~60 FPS) quando gravando/processando/transicionando; 75ms em repouso econômico
        need_fast_fps = is_active or abs(self._expand_prog - target_expand) > 0.015
        delay_ms = 16 if need_fast_fps else 75
        self.root.after(delay_ms, self._tick)

    def _present_rgba_image(self, final_img: Image.Image) -> None:
        """
        Exibe a imagem RGBA usando DWM UpdateLayeredWindow (transparência alpha real de 32 bits por pixel)
        no Windows, ou fallback limpo com alpha compositing no Canvas.
        """
        if self._use_layered_dwm and is_windows() and self._hwnd:
            try:
                W, H = self.width, self.height
                arr = np.array(final_img, dtype=np.uint16)
                alpha = arr[:, :, 3:4]
                # Pré-multiplica RGB pelo canal Alpha para composição DWM perfeita
                rgb_pre = (arr[:, :, 0:3] * alpha) // 255
                bgra = np.zeros((H, W, 4), dtype=np.uint8)
                bgra[:, :, 0] = rgb_pre[:, :, 2]
                bgra[:, :, 1] = rgb_pre[:, :, 1]
                bgra[:, :, 2] = rgb_pre[:, :, 0]
                bgra[:, :, 3] = arr[:, :, 3]
                raw_bytes = bgra.tobytes()

                hdc_screen = user32.GetDC(0)
                hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
                bmi = _BITMAPINFOHEADER(
                    ctypes.sizeof(_BITMAPINFOHEADER), W, -H, 1, 32, 0, 0, 0, 0, 0, 0
                )
                ppv_bits = ctypes.c_void_p()
                hbmp = gdi32.CreateDIBSection(
                    hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(ppv_bits), None, 0
                )
                if hbmp:
                    old_bmp = gdi32.SelectObject(hdc_mem, hbmp)
                    ctypes.memmove(ppv_bits, raw_bytes, len(raw_bytes))
                    pt_win = _POINT(self.pos_x, self.pos_y)
                    sz = _SIZE(W, H)
                    pt_src = _POINT(0, 0)
                    blend = _BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_ALPHA = 1
                    res = user32.UpdateLayeredWindow(
                        self._hwnd,
                        hdc_screen,
                        ctypes.byref(pt_win),
                        ctypes.byref(sz),
                        hdc_mem,
                        ctypes.byref(pt_src),
                        0,
                        ctypes.byref(blend),
                        2,  # ULW_ALPHA = 2
                    )
                    gdi32.SelectObject(hdc_mem, old_bmp)
                    gdi32.DeleteObject(hbmp)
                    gdi32.DeleteDC(hdc_mem)
                    user32.ReleaseDC(0, hdc_screen)
                    if res:
                        return
                else:
                    gdi32.DeleteDC(hdc_mem)
                    user32.ReleaseDC(0, hdc_screen)
            except Exception:
                self._use_layered_dwm = False

        # Fallback: compõe suavemente sobre fundo escuro antes de aplicar a máscara
        dark_matte = Image.new("RGBA", (self.width, self.height), (12, 13, 20, 255))
        composited = Image.alpha_composite(dark_matte, final_img).convert("RGB")
        bg_img = Image.new("RGB", (self.width, self.height), (1, 1, 1))
        mask = final_img.split()[3].point(lambda a: 255 if a > 45 else 0)
        bg_img.paste(composited, (0, 0), mask)
        self._tk_img = ImageTk.PhotoImage(bg_img)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._tk_img, anchor="nw")

    def _render_frame(self) -> None:
        scale = 3
        W = self.width * scale
        H = self.height * scale
        cx = W // 2
        cy = H // 2

        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Dimensões dinâmicas da cápsula com interpolação elástica (_expand_prog)
        ep = max(0.0, min(1.0, self._expand_prog))
        pw = int((32 + ep * 10) * scale)
        ph = int((86 + ep * 64) * scale)
        x0 = cx - pw // 2
        y0 = cy - ph // 2
        x1 = x0 + pw
        y1 = y0 + ph
        radius = pw // 2

        is_enabled = getattr(self, "tool_enabled", True)
        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_audio_mode = self.state == "recording_audio"
        is_locked = self.state == "recording_locked"

        # Seleção de paleta harmônica de acordo com o estado
        if is_rec:
            if is_audio_mode:
                c_primary = (244, 63, 94)    # Rosa/Vermelho Studio Broadcast
                c_secondary = (251, 146, 60) # Coral/Laranja quente
            elif is_locked:
                c_primary = (56, 189, 248)   # Ciano Elétrico (Mãos-Livres)
                c_secondary = (168, 85, 247) # Violeta Neon
            else:
                c_primary = (168, 85, 247)   # Roxo NexFlow Flagship
                c_secondary = (56, 189, 248) # Ciano Aurora
        elif self.state == "processing":
            c_primary = (99, 102, 241)
            c_secondary = (56, 189, 248)
        elif self.state == "done":
            c_primary = (16, 185, 129)
            c_secondary = (52, 211, 153)
        elif self.state == "cancelled":
            c_primary = (244, 63, 94)
            c_secondary = (251, 113, 133)
        else:
            if is_enabled:
                c_primary = (139, 92, 246)
                c_secondary = (99, 102, 241)
            else:
                c_primary = (245, 158, 11)
                c_secondary = (217, 119, 6)

        # -----------------------------------------------------------------
        # 1. AURA EXTERNA REATIVA À VOZ (Ambient Glow Multicamada)
        # -----------------------------------------------------------------
        voice_boost = min(1.0, max(0.0, (self._voice_energy - 0.08) * 1.45)) if is_rec else 0.0
        breath = 0.5 + 0.5 * math.sin(self._anim_phase * (1.5 if is_rec else 0.7))

        max_glow_steps = 5 if is_rec else 3
        for g_step in range(max_glow_steps, 0, -1):
            spread = int(g_step * (2.2 + voice_boost * 2.0) * scale)
            base_alpha = (28 + int(voice_boost * 55) + int(breath * 14)) if is_rec else int(18 + breath * 10)
            g_alpha = max(4, int(base_alpha / (g_step * 0.85)))
            glow_col = _lerp_color(c_primary, c_secondary, g_step / float(max_glow_steps))
            draw.rounded_rectangle(
                [x0 - spread, y0 - spread, x1 + spread, y1 + spread],
                radius=radius + spread,
                fill=(glow_col[0], glow_col[1], glow_col[2], g_alpha),
            )

        # -----------------------------------------------------------------
        # 2. CORPO OBSIDIAN GLASS + REFLEXO ESPECULAR
        # -----------------------------------------------------------------
        # Fundo Obsidian profundo
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=radius,
            fill=(11, 13, 22, 246),
        )

        # Brilho interno sutil no topo da cápsula (efeito vidro curvo Apple)
        inner_pad = int(2.2 * scale)
        draw.rounded_rectangle(
            [x0 + inner_pad, y0 + inner_pad, x1 - inner_pad, y1 - inner_pad],
            radius=max(2, radius - inner_pad),
            outline=(255, 255, 255, 24),
            width=int(1.0 * scale),
        )

        # Borda luminosa dinâmica (pulsa com a voz durante gravação)
        border_col = _lerp_color(c_primary, (235, 245, 255), voice_boost * 0.45)
        border_alpha = 235 if is_rec else 205
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=radius,
            outline=(border_col[0], border_col[1], border_col[2], border_alpha),
            width=int(1.8 * scale),
        )

        # -----------------------------------------------------------------
        # 3. CONTEÚDO INTERNO POR ESTADO
        # -----------------------------------------------------------------
        if self.state == "idle":
            # Joia superior respirante
            dot_y = y0 + int(15 * scale)
            dot_r = int(3.8 * scale)
            if is_enabled:
                p_alpha = int(75 + 65 * breath)
                draw.ellipse(
                    [cx - dot_r * 2, dot_y - dot_r * 2, cx + dot_r * 2, dot_y + dot_r * 2],
                    fill=(c_primary[0], c_primary[1], c_primary[2], p_alpha),
                )
                draw.ellipse(
                    [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                    fill=(196, 181, 253, 255),
                )
                # Brilho especular na joia
                hl_r = max(1, dot_r // 3)
                draw.ellipse(
                    [cx - dot_r // 2, dot_y - dot_r // 2, cx - dot_r // 2 + hl_r * 2, dot_y - dot_r // 2 + hl_r * 2],
                    fill=(255, 255, 255, 220),
                )
            else:
                draw.ellipse(
                    [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                    fill=(245, 158, 11, 255),
                )

            # Logotipo central ou ícone minimalista de ondas
            if self.logo_img:
                logo_sz = int(19 * scale)
                logo_resized = self.logo_img.resize((logo_sz, logo_sz), Image.Resampling.LANCZOS)
                if not is_enabled:
                    r, g, b, a = logo_resized.split()
                    a = a.point(lambda p: int(p * 0.45))
                    logo_resized = Image.merge("RGBA", (r, g, b, a))
                img.paste(logo_resized, (int(cx - logo_sz / 2), int(cy - logo_sz / 2)), logo_resized)
            else:
                bar_w = int(2.2 * scale)
                bar_gap = int(3.2 * scale)
                heights = [7 * scale, 13 * scale, 7 * scale]
                xs = [cx - bar_w - bar_gap, cx, cx + bar_w + bar_gap]
                col = (196, 181, 253, 225) if is_enabled else (245, 158, 11, 180)
                for bx, bh in zip(xs, heights):
                    draw.rounded_rectangle(
                        [bx - bar_w // 2, cy - bh // 2, bx + bar_w // 2, cy + bh // 2],
                        radius=bar_w // 2,
                        fill=col,
                    )

            # Indicador inferior
            bot_y = y1 - int(14 * scale)
            if is_enabled:
                pill_w = int(8 * scale)
                pill_h = int(2.4 * scale)
                draw.rounded_rectangle(
                    [cx - pill_w // 2, bot_y - pill_h // 2, cx + pill_w // 2, bot_y + pill_h // 2],
                    radius=pill_h // 2,
                    fill=(148, 163, 184, 170),
                )
            else:
                pw_p = int(1.6 * scale)
                ph_p = int(6 * scale)
                draw.rectangle([cx - 3 * scale, bot_y - ph_p // 2, cx - 3 * scale + pw_p, bot_y + ph_p // 2], fill=(245, 158, 11, 210))
                draw.rectangle([cx + 1.5 * scale, bot_y - ph_p // 2, cx + 1.5 * scale + pw_p, bot_y + ph_p // 2], fill=(245, 158, 11, 210))

        elif is_rec:
            # --- TOPO: ORBE ACÚSTICO COM ONDAS DE CHOQUE REATIVAS À VOZ ---
            orb_y = y0 + int(18 * scale)
            base_orb_r = int((4.2 + voice_boost * 1.6) * scale)

            # Anel de onda expansiva (ripple) quando o usuário fala
            ripple_prog = (self._ripple_phase % 1.0)
            ripple_r = int(base_orb_r + ripple_prog * (7.5 + voice_boost * 4.5) * scale)
            ripple_alpha = int((1.0 - ripple_prog) * (95 + voice_boost * 115))
            if ripple_alpha > 8:
                draw.ellipse(
                    [cx - ripple_r, orb_y - ripple_r, cx + ripple_r, orb_y + ripple_r],
                    outline=(c_secondary[0], c_secondary[1], c_secondary[2], ripple_alpha),
                    width=max(1, int(1.4 * scale)),
                )

            # Halo interno do orbe
            halo_r = int(base_orb_r * 1.75)
            draw.ellipse(
                [cx - halo_r, orb_y - halo_r, cx + halo_r, orb_y + halo_r],
                fill=(c_primary[0], c_primary[1], c_primary[2], int(105 + voice_boost * 110)),
            )
            # Núcleo do orbe
            orb_core_col = _lerp_color(c_primary, (255, 255, 255), 0.35 + voice_boost * 0.45)
            draw.ellipse(
                [cx - base_orb_r, orb_y - base_orb_r, cx + base_orb_r, orb_y + base_orb_r],
                fill=(orb_core_col[0], orb_core_col[1], orb_core_col[2], 255),
            )

            # Cronômetro digital minimalista renderizado com anti-aliasing perfeito
            dur = int(self.get_recording_duration())
            mins, secs = divmod(dur, 60)
            time_str = f"{secs}s" if mins == 0 else f"{mins}:{secs:02d}"
            timer_y = y0 + int(34 * scale)
            try:
                bbox = draw.textbbox((0, 0), time_str, font=self._timer_font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                draw.text(
                    (cx - tw // 2, timer_y - th // 2),
                    time_str,
                    font=self._timer_font,
                    fill=(203, 213, 225, 230),
                )
            except Exception:
                pass

            # --- CENTRO: ESPECTRO FLUIDO DE 9 BANDAS HARMÔNICAS ---
            num_bars = 9
            bar_h = int(3.2 * scale)
            bar_gap = int(3.7 * scale)
            total_wave_h = num_bars * bar_h + (num_bars - 1) * bar_gap
            wave_top_y = cy - total_wave_h // 2 + int(5 * scale)

            center_idx = (num_bars - 1) / 2.0
            for i in range(num_bars):
                b_val = self._smooth_bars[i] if i < len(self._smooth_bars) else 0.10
                dist_from_center = abs(i - center_idx) / center_idx  # 0.0 no centro -> 1.0 nas pontas
                envelope = 1.0 - 0.28 * (dist_from_center ** 1.5)

                # Movimento orgânico de onda viajante + energia real da frequência da voz
                travel_wave = 0.07 * math.sin(self._anim_phase * 2.4 - i * 0.65)
                idle_breathe = 0.04 * math.cos(self._anim_phase * 1.3 + i * 0.8)
                lvl = min(1.0, max(0.11, (b_val * envelope) + travel_wave + idle_breathe))

                max_half_w = (pw // 2) - int(5.0 * scale)
                min_half_w = int(3.2 * scale)
                bar_w_half = int(min_half_w + lvl * (max_half_w - min_half_w))

                by0 = wave_top_y + i * (bar_h + bar_gap)
                by1 = by0 + bar_h

                # Cor gradiente da barra (interpola entre primária, secundária e núcleo branco quente nos picos)
                color_t = min(1.0, max(0.0, (lvl - 0.12) / 0.78))
                bar_rgb = _lerp_color(c_primary, c_secondary, (i / float(num_bars - 1)) * 0.65 + color_t * 0.35)
                if lvl > 0.58:
                    hot_t = min(1.0, (lvl - 0.58) / 0.42)
                    bar_rgb = _lerp_color(bar_rgb, (248, 250, 252), hot_t * 0.65)

                # Halo luminoso ao redor de cada barra ativa
                if lvl > 0.22:
                    glow_pad = int(1.6 * scale)
                    draw.rounded_rectangle(
                        [cx - bar_w_half - glow_pad, by0 - glow_pad // 2, cx + bar_w_half + glow_pad, by1 + glow_pad // 2],
                        radius=(bar_h + glow_pad) // 2,
                        fill=(bar_rgb[0], bar_rgb[1], bar_rgb[2], int(55 + lvl * 75)),
                    )

                # Cápsula principal da barra de onda
                draw.rounded_rectangle(
                    [cx - bar_w_half, by0, cx + bar_w_half, by1],
                    radius=bar_h // 2,
                    fill=(bar_rgb[0], bar_rgb[1], bar_rgb[2], 255),
                )

                # Núcleo especular brilhante no centro da barra quando a voz está forte
                if lvl > 0.38:
                    core_w_half = max(int(1.8 * scale), int(bar_w_half * 0.52))
                    core_pad_y = max(1, int(0.7 * scale))
                    draw.rounded_rectangle(
                        [cx - core_w_half, by0 + core_pad_y, cx + core_w_half, by1 - core_pad_y],
                        radius=max(1, (bar_h - 2 * core_pad_y) // 2),
                        fill=(255, 255, 255, int(110 + lvl * 120)),
                    )

            # --- BASE: BOTÃO GLASS DE CANCELAR (×) ---
            btn_y = y1 - int(17 * scale)
            btn_r = int(7.8 * scale)
            draw.ellipse(
                [cx - btn_r, btn_y - btn_r, cx + btn_r, btn_y + btn_r],
                fill=(28, 32, 48, 240),
                outline=(255, 255, 255, 38),
                width=max(1, int(1.0 * scale)),
            )
            off = int(2.7 * scale)
            x_col = (186, 196, 218, 240)
            draw.line([cx - off, btn_y - off, cx + off, btn_y + off], fill=x_col, width=int(1.7 * scale))
            draw.line([cx - off, btn_y + off, cx + off, btn_y - off], fill=x_col, width=int(1.7 * scale))

        elif self.state == "processing":
            # --- ORBITAL DUPLO DE IA ---
            spin_r = int(10.0 * scale)
            # Núcleo central pulsante
            core_r = int((3.2 + 0.8 * breath) * scale)
            draw.ellipse(
                [cx - core_r * 2, cy - core_r * 2, cx + core_r * 2, cy + core_r * 2],
                fill=(99, 102, 241, 80),
            )
            draw.ellipse(
                [cx - core_r, cy - core_r, cx + core_r, cy + core_r],
                fill=(224, 231, 255, 255),
            )
            # Partículas orbitais com cauda de cometa
            num_dots = 10
            for i in range(num_dots):
                ang = self._anim_phase * 2.2 + i * (2 * math.pi / num_dots)
                px = cx + int(spin_r * math.cos(ang))
                py = cy + int(spin_r * math.sin(ang))
                prog = (i + 1) / float(num_dots)
                alpha = int(45 + 210 * (prog ** 1.4))
                pr = int((1.4 + 1.5 * prog) * scale)
                dot_col = _lerp_color(c_primary, c_secondary, prog)
                draw.ellipse(
                    [px - pr, py - pr, px + pr, py + pr],
                    fill=(dot_col[0], dot_col[1], dot_col[2], alpha),
                )

        elif self.state in ("done", "cancelled"):
            is_ok = self.state == "done"
            badge_r = int(11.0 * scale)
            draw.ellipse(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                fill=(c_primary[0], c_primary[1], c_primary[2], 45),
            )
            if is_ok:
                p1 = (cx - int(5.5 * scale), cy + int(0.5 * scale))
                p2 = (cx - int(1.5 * scale), cy + int(4.8 * scale))
                p3 = (cx + int(6.2 * scale), cy - int(3.8 * scale))
                draw.line([p1, p2], fill=(52, 211, 153, 255), width=int(2.4 * scale))
                draw.line([p2, p3], fill=(52, 211, 153, 255), width=int(2.4 * scale))
            else:
                off = int(4.2 * scale)
                draw.line([cx - off, cy - off, cx + off, cy + off], fill=(251, 113, 133, 255), width=int(2.2 * scale))
                draw.line([cx - off, cy + off, cx + off, cy - off], fill=(251, 113, 133, 255), width=int(2.2 * scale))

        # Supersampling 3x -> 1x com filtro LANCZOS
        final_img = img.resize((self.width, self.height), Image.Resampling.LANCZOS)
        self._present_rgba_image(final_img)
