import ctypes
from ctypes import wintypes
import math
import os
import time
import tkinter as tk
from typing import Callable, List, Optional, Tuple
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageTk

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
    Pílula Flutuante Nexbrand Edition (Preto Grafite, Laranja Vivo e Bege Clarinho).
    - 100% acoplada à fala real: em silêncio as barras ficam paradas no centro; ao falar,
      as barras se movem vigorosamente com cada sílaba.
    - Carregamento fluido por onda líquida contínua + arco de luz (sem bolinhas).
    """

    GRAPHITE_DARK = (18, 18, 17)       # #121211 Preto Grafite Profundo
    GRAPHITE_BORDER = (52, 49, 45)     # #34312D Borda Grafite
    ORANGE_VIVID = (255, 90, 31)       # #FF5A1F Laranja Vivo Nexbrand
    ORANGE_WARM = (255, 140, 82)       # #FF8C52 Laranja Quente
    CREAM_LIGHT = (245, 240, 230)      # #F5F0E6 Bege Clarinho
    CREAM_MUTED = (168, 162, 150)      # #A8A296 Bege Acinzentado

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
        get_voice_level: Optional[Callable[[], float]] = None,
    ):
        self.root = root
        self.get_waveform_bars = get_waveform_bars
        self.get_voice_level = get_voice_level
        self.get_recording_duration = get_recording_duration
        self.on_open_settings = on_open_settings
        self.on_stop_clicked = on_stop_clicked
        self.on_cancel_clicked = on_cancel_clicked
        self.on_position_changed = on_position_changed

        self.hotkey_label = hotkey_label
        self.visibility_mode = visibility_mode
        self.tool_enabled = True
        self.active_mode = "smart_ai"

        self.state = "idle"
        self.status_text = ""
        self._anim_phase = 0.0
        self._state_until = 0.0

        self._expand_prog = 0.0
        self._smooth_bars = [0.05] * 9
        self._voice_energy = 0.0
        self._ripple_phase = 0.0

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

        self.width = 64
        self.height = 180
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

    def update_preferences(
        self,
        hotkey_label: str,
        visibility_mode: str,
        tool_enabled: bool = True,
        active_mode: str = "smart_ai",
    ) -> None:
        self.hotkey_label = hotkey_label
        self.visibility_mode = visibility_mode
        self.tool_enabled = tool_enabled
        self.active_mode = active_mode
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
        self.set_state("done", "✓ Pílula aqui!", auto_revert_s=1.5)
        self.on_position_changed(self.pos_x, self.pos_y)

    def _tick(self) -> None:
        now = time.perf_counter()
        if self._state_until > 0 and now >= self._state_until:
            self._state_until = 0.0
            self.set_state("idle")

        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_proc = self.state == "processing"
        is_active = self.state != "idle"

        self._anim_phase += 0.16 if is_active else 0.06

        target_expand = 1.0 if is_rec else (0.65 if is_proc else 0.0)
        self._expand_prog += (target_expand - self._expand_prog) * (0.32 if is_active else 0.22)

        if is_rec:
            raw_bars = self.get_waveform_bars()
            direct_lvl = self.get_voice_level() if self.get_voice_level else 0.0
            n_bars = len(self._smooth_bars)

            if direct_lvl > self._voice_energy:
                self._voice_energy = self._voice_energy * 0.25 + direct_lvl * 0.75
            else:
                self._voice_energy = self._voice_energy * 0.65 + direct_lvl * 0.35

            # REGRA DE OURO DE UX:
            # Se há voz real sendo captada (direct_lvl > 0.06), as barras se movem intensamente com a fala!
            # Se o usuário estiver em silêncio (direct_lvl <= 0.06), as barras recolhem para 0.05 e ficam paradas!
            is_speaking_now = direct_lvl > 0.06
            for i in range(n_bars):
                if is_speaking_now:
                    rb = raw_bars[i] if i < len(raw_bars) else 0.3
                    # Modulação viva proporcional à voz real para movimento fluido em todas as 9 barras
                    wave_motion = 0.32 * direct_lvl * math.sin(self._anim_phase * (3.6 + (i % 3) * 0.8) - i * 0.95)
                    target_b = min(1.0, max(0.22, rb + wave_motion))
                else:
                    target_b = 0.05

                cur = self._smooth_bars[i]
                if target_b > cur:
                    self._smooth_bars[i] = cur + (target_b - cur) * 0.82
                else:
                    self._smooth_bars[i] = cur + (target_b - cur) * 0.48

            if is_speaking_now:
                self._ripple_phase += 0.18 + self._voice_energy * 0.25
        else:
            self._voice_energy *= 0.70
            self._smooth_bars = [b * 0.70 + 0.05 * 0.30 for b in self._smooth_bars]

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

        need_fast_fps = is_active or abs(self._expand_prog - target_expand) > 0.015
        delay_ms = 16 if need_fast_fps else 90
        self.root.after(delay_ms, self._tick)

    def _present_rgba_image(self, final_img: Image.Image) -> None:
        if self._use_layered_dwm and is_windows() and self._hwnd:
            try:
                W, H = self.width, self.height
                arr = np.array(final_img, dtype=np.uint16)
                alpha = arr[:, :, 3:4]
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
                    blend = _BLENDFUNCTION(0, 0, 255, 1)
                    res = user32.UpdateLayeredWindow(
                        self._hwnd,
                        hdc_screen,
                        ctypes.byref(pt_win),
                        ctypes.byref(sz),
                        hdc_mem,
                        ctypes.byref(pt_src),
                        0,
                        ctypes.byref(blend),
                        2,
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

        dark_matte = Image.new("RGBA", (self.width, self.height), (18, 18, 17, 255))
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

        ep = max(0.0, min(1.0, self._expand_prog))
        pw = int((32 + ep * 15) * scale)
        ph = int((84 + ep * 68) * scale)
        x0 = cx - pw // 2
        y0 = cy - ph // 2
        x1 = x0 + pw
        y1 = y0 + ph
        radius = pw // 2

        is_enabled = getattr(self, "tool_enabled", True)
        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_proc = self.state == "processing"
        is_prompt = self.active_mode == "prompt_mode"

        # -----------------------------------------------------------------
        # 1. HALO EXTERNO REATIVO À VOZ (Aparece SOMENTE quando há voz real ou processando)
        # -----------------------------------------------------------------
        voice_boost = min(1.0, max(0.0, self._voice_energy)) if is_rec else 0.0
        if (is_rec and voice_boost > 0.06) or is_proc:
            for g_step in range(4, 0, -1):
                spread = int(g_step * (1.5 + voice_boost * 2.4) * scale)
                base_alpha = int(16 + voice_boost * 64) if is_rec else 28
                g_alpha = max(3, int(base_alpha / (g_step * 0.9)))
                draw.rounded_rectangle(
                    [x0 - spread, y0 - spread, x1 + spread, y1 + spread],
                    radius=radius + spread,
                    fill=(255, 90, 31, g_alpha),
                )

        # -----------------------------------------------------------------
        # 2. CÁPSULA PRETO GRAFITE + BORDA
        # -----------------------------------------------------------------
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=radius,
            fill=(18, 18, 17, 250),  # Preto Grafite #121211
        )

        inner_pad = int(2.0 * scale)
        draw.rounded_rectangle(
            [x0 + inner_pad, y0 + inner_pad, x1 - inner_pad, y1 - inner_pad],
            radius=max(2, radius - inner_pad),
            outline=(245, 240, 230, 16),
            width=int(1.0 * scale),
        )

        if is_rec:
            # Borda fica Grafite discreta no silêncio e acende em Laranja Vivo -> Bege quando você fala!
            border_col = _lerp_color((82, 76, 68), self.ORANGE_VIVID, min(1.0, voice_boost * 1.4))
            if voice_boost > 0.55:
                border_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, (voice_boost - 0.55) / 0.45)
            border_alpha = 245
        elif is_proc or self.state == "done":
            border_col = self.ORANGE_VIVID
            border_alpha = 235
        else:
            border_col = (68, 64, 58) if is_enabled else (90, 75, 50)
            border_alpha = 215

        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=radius,
            outline=(border_col[0], border_col[1], border_col[2], border_alpha),
            width=int(1.7 * scale),
        )

        # -----------------------------------------------------------------
        # 3. CONTEÚDO INTERNO POR ESTADO
        # -----------------------------------------------------------------
        if self.state == "idle":
            # Repouso: 100% calmo e estático (sem movimento falso) para contrastar com o estado falando
            dot_y = y0 + int(15 * scale)
            dot_r = int(3.4 * scale)
            dot_col = (255, 90, 31, 245) if is_enabled else (120, 114, 105, 180)
            draw.ellipse(
                [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                fill=dot_col,
            )

            # Centro: 3 barras verticais minimalistas estáticas em Bege Clarinho
            bar_w = int(2.4 * scale)
            bar_gap = int(3.6 * scale)
            heights = [7 * scale, 13 * scale, 7 * scale]
            xs = [cx - bar_w - bar_gap, cx, cx + bar_w + bar_gap]
            for idx_b, (bx, bh) in enumerate(zip(xs, heights)):
                col = (245, 240, 230, 230) if idx_b == 1 else (168, 162, 150, 185)
                if not is_enabled:
                    col = (100, 96, 88, 140)
                draw.rounded_rectangle(
                    [bx - bar_w // 2, cy - bh // 2, bx + bar_w // 2, cy + bh // 2],
                    radius=bar_w // 2,
                    fill=col,
                )

            bot_y = y1 - int(14 * scale)
            pill_w = int(8 * scale)
            pill_h = int(2.2 * scale)
            bot_col = (255, 90, 31, 210) if is_prompt else (168, 162, 150, 140)
            draw.rounded_rectangle(
                [cx - pill_w // 2, bot_y - pill_h // 2, cx + pill_w // 2, bot_y + pill_h // 2],
                radius=pill_h // 2,
                fill=bot_col,
            )

        elif is_rec:
            # --- TOPO: ORBE REATIVO À VOZ ---
            orb_y = y0 + int(17 * scale)
            base_orb_r = int((3.6 + voice_boost * 2.2) * scale)

            if voice_boost > 0.08:
                ripple_prog = self._ripple_phase % 1.0
                ripple_r = int(base_orb_r + ripple_prog * (7.5 + voice_boost * 5.5) * scale)
                ripple_alpha = int((1.0 - ripple_prog) * (95 + voice_boost * 125))
                if ripple_alpha > 8:
                    draw.ellipse(
                        [cx - ripple_r, orb_y - ripple_r, cx + ripple_r, orb_y + ripple_r],
                        outline=(255, 90, 31, ripple_alpha),
                        width=max(1, int(1.5 * scale)),
                    )
                halo_r = int(base_orb_r * 1.75)
                draw.ellipse(
                    [cx - halo_r, orb_y - halo_r, cx + halo_r, orb_y + halo_r],
                    fill=(255, 90, 31, int(90 + voice_boost * 130)),
                )

            orb_col = _lerp_color((130, 122, 112), self.ORANGE_VIVID, min(1.0, voice_boost * 1.5))
            if voice_boost > 0.5:
                orb_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, (voice_boost - 0.5) * 1.2)
            draw.ellipse(
                [cx - base_orb_r, orb_y - base_orb_r, cx + base_orb_r, orb_y + base_orb_r],
                fill=(orb_col[0], orb_col[1], orb_col[2], 255),
            )

            # Cronômetro em Bege Clarinho
            dur = int(self.get_recording_duration())
            mins, secs = divmod(dur, 60)
            time_str = f"{secs}s" if mins == 0 else f"{mins}:{secs:02d}"
            timer_y = y0 + int(33 * scale)
            try:
                bbox = draw.textbbox((0, 0), time_str, font=self._timer_font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                draw.text(
                    (cx - tw // 2, timer_y - th // 2),
                    time_str,
                    font=self._timer_font,
                    fill=(245, 240, 230, 225),
                )
            except Exception:
                pass

            # --- CENTRO: 9 BARRAS 100% ATRELADAS À FALA REAL ---
            num_bars = 9
            bar_h = int(3.4 * scale)
            bar_gap = int(3.8 * scale)
            total_wave_h = num_bars * bar_h + (num_bars - 1) * bar_gap
            wave_top_y = cy - total_wave_h // 2 + int(5 * scale)

            max_half_w = (pw // 2) - int(4.2 * scale)
            min_half_w = int(2.4 * scale)  # Ponto curto imóvel no silêncio

            for i in range(num_bars):
                lvl = self._smooth_bars[i] if i < len(self._smooth_bars) else 0.05
                lvl = min(1.0, max(0.05, lvl))

                bar_w_half = int(min_half_w + ((lvl - 0.05) / 0.95) * (max_half_w - min_half_w))
                by0 = wave_top_y + i * (bar_h + bar_gap)
                by1 = by0 + bar_h

                if lvl <= 0.09:
                    # Silêncio: barra curta cinza-grafite indicando que aguarda fala
                    bar_rgb = (82, 78, 72)
                else:
                    # Falando: Laranja Vivo intenso -> Bege Clarinho luminoso!
                    t_col = min(1.0, (lvl - 0.09) / 0.75)
                    bar_rgb = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, t_col * 0.88)

                if lvl > 0.16:
                    glow_pad = int(1.6 * scale)
                    draw.rounded_rectangle(
                        [cx - bar_w_half - glow_pad, by0 - glow_pad // 2, cx + bar_w_half + glow_pad, by1 + glow_pad // 2],
                        radius=(bar_h + glow_pad) // 2,
                        fill=(255, 90, 31, int(55 + lvl * 85)),
                    )

                draw.rounded_rectangle(
                    [cx - bar_w_half, by0, cx + bar_w_half, by1],
                    radius=bar_h // 2,
                    fill=(bar_rgb[0], bar_rgb[1], bar_rgb[2], 255),
                )

                if lvl > 0.32:
                    core_w_half = max(int(1.8 * scale), int(bar_w_half * 0.56))
                    core_pad_y = max(1, int(0.7 * scale))
                    draw.rounded_rectangle(
                        [cx - core_w_half, by0 + core_pad_y, cx + core_w_half, by1 - core_pad_y],
                        radius=max(1, (bar_h - 2 * core_pad_y) // 2),
                        fill=(245, 240, 230, int(145 + lvl * 105)),
                    )

            # --- BASE: BOTÃO CANCELAR (×) ---
            btn_y = y1 - int(17 * scale)
            btn_r = int(7.6 * scale)
            draw.ellipse(
                [cx - btn_r, btn_y - btn_r, cx + btn_r, btn_y + btn_r],
                fill=(32, 31, 29, 245),
                outline=(245, 240, 230, 35),
                width=max(1, int(1.0 * scale)),
            )
            off = int(2.6 * scale)
            x_col = (245, 240, 230, 220)
            draw.line([cx - off, btn_y - off, cx + off, btn_y + off], fill=x_col, width=int(1.7 * scale))
            draw.line([cx - off, btn_y + off, cx + off, btn_y - off], fill=x_col, width=int(1.7 * scale))

        elif is_proc:
            # --- CARREGAMENTO FLUIDO (Sem bolinhas! Arco Contínuo + Onda Líquida Vertical) ---
            # 1. Anel contínuo com arco deslizante no topo
            arc_y = y0 + int(22 * scale)
            arc_r = int(8.2 * scale)
            bbox_arc = [cx - arc_r, arc_y - arc_r, cx + arc_r, arc_y + arc_r]
            # Trilho sutil de fundo do anel
            draw.ellipse(bbox_arc, outline=(55, 52, 48, 180), width=int(2.2 * scale))
            # Arco contínuo giratório em Laranja Vivo + Ponta Bege Clarinho
            start_deg = int((self._anim_phase * 145) % 360)
            draw.arc(
                bbox_arc,
                start=start_deg,
                end=start_deg + 210,
                fill=(255, 90, 31, 255),
                width=int(2.4 * scale),
            )
            draw.arc(
                bbox_arc,
                start=start_deg + 165,
                end=start_deg + 215,
                fill=(245, 240, 230, 255),
                width=int(2.4 * scale),
            )

            # 2. Onda Líquida Contínua nas 7 barras centrais (efeito Equalizador de Seda)
            num_w_bars = 7
            bar_h = int(3.2 * scale)
            bar_gap = int(4.0 * scale)
            total_wh = num_w_bars * bar_h + (num_w_bars - 1) * bar_gap
            w_top = cy - total_wh // 2 + int(12 * scale)
            max_hw = (pw // 2) - int(5.5 * scale)
            min_hw = int(3.5 * scale)

            for i in range(num_w_bars):
                # Onda senoidal ascendente contínua
                wave_val = 0.5 + 0.5 * math.sin(self._anim_phase * 2.6 - i * 0.72)
                hw = int(min_hw + (wave_val ** 1.3) * (max_hw - min_hw))
                by0 = w_top + i * (bar_h + bar_gap)
                by1 = by0 + bar_h
                b_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, wave_val * 0.85)
                draw.rounded_rectangle(
                    [cx - hw, by0, cx + hw, by1],
                    radius=bar_h // 2,
                    fill=(b_col[0], b_col[1], b_col[2], int(150 + 105 * wave_val)),
                )

        elif self.state in ("done", "cancelled"):
            is_ok = self.state == "done"
            badge_r = int(11.0 * scale)
            draw.ellipse(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                fill=(255, 90, 31, 45) if is_ok else (239, 68, 68, 45),
            )
            if is_ok:
                p1 = (cx - int(5.5 * scale), cy + int(0.5 * scale))
                p2 = (cx - int(1.5 * scale), cy + int(4.8 * scale))
                p3 = (cx + int(6.2 * scale), cy - int(3.8 * scale))
                draw.line([p1, p2], fill=(245, 240, 230, 255), width=int(2.4 * scale))
                draw.line([p2, p3], fill=(255, 90, 31, 255), width=int(2.4 * scale))
            else:
                off = int(4.2 * scale)
                draw.line([cx - off, cy - off, cx + off, cy + off], fill=(239, 68, 68, 255), width=int(2.2 * scale))
                draw.line([cx - off, cy + off, cx + off, cy - off], fill=(239, 68, 68, 255), width=int(2.2 * scale))

        final_img = img.resize((self.width, self.height), Image.Resampling.LANCZOS)
        self._present_rgba_image(final_img)
