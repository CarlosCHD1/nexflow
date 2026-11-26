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
    - 60 FPS com DWM Per-Pixel Alpha (32-bit RGBA) e supersampling 3x.
    - Barras de ondas ultra-reativas à voz: permanecem mínimas em silêncio e dançam com
      alta amplitude em Laranja Vivo -> Bege Clarinho a cada sílaba falada.
    """

    # Paleta Oficial Nexbrand
    GRAPHITE_DARK = (18, 18, 17)       # #121211 Preto Grafite Profundo
    GRAPHITE_BORDER = (48, 46, 42)     # #302E2A Borda Grafite
    ORANGE_VIVID = (255, 90, 31)       # #FF5A1F Laranja Vivo Nexbrand
    ORANGE_WARM = (255, 132, 75)       # #FF844B Laranja Quente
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

        self.state = "idle"
        self.status_text = ""
        self._anim_phase = 0.0
        self._state_until = 0.0

        self._expand_prog = 0.0
        self._smooth_bars = [0.06] * 9
        self._voice_energy = 0.0
        self._ripple_phase = 0.0

        self.logo_img = None
        try:
            logo_p = get_resource_path(os.path.join("assets", "icon_32.png"))
            if logo_p.exists():
                self.logo_img = Image.open(str(logo_p)).convert("RGBA")
        except Exception:
            pass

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

        self.width = 62
        self.height = 178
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
        self.set_state("done", "✓ Pílula aqui!", auto_revert_s=1.5)
        self.on_position_changed(self.pos_x, self.pos_y)

    def _tick(self) -> None:
        now = time.perf_counter()
        if self._state_until > 0 and now >= self._state_until:
            self._state_until = 0.0
            self.set_state("idle")

        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_active = self.state != "idle"

        self._anim_phase += 0.14 if is_active else 0.07

        target_expand = 1.0 if is_rec else (0.35 if self.state == "processing" else 0.0)
        self._expand_prog += (target_expand - self._expand_prog) * (0.30 if is_active else 0.20)

        if is_rec:
            raw_bars = self.get_waveform_bars()
            direct_lvl = self.get_voice_level() if self.get_voice_level else 0.0
            n_bars = len(self._smooth_bars)
            max_bar = max(raw_bars) if raw_bars else 0.06
            current_e = max(direct_lvl, (sum(raw_bars) / max(1, len(raw_bars))) if raw_bars else 0.0, max_bar * 0.85)

            if current_e > self._voice_energy:
                self._voice_energy = self._voice_energy * 0.35 + current_e * 0.65
            else:
                self._voice_energy = self._voice_energy * 0.72 + current_e * 0.28

            # Quando o usuário está falando, adiciona oscilação harmônica viva a 60 FPS em cada barra
            # para que as barras dancem continuamente com a fala!
            is_speaking_now = self._voice_energy > 0.10
            for i in range(n_bars):
                rb = raw_bars[i] if i < len(raw_bars) else 0.06
                if is_speaking_now:
                    # Modulação harmônica dinâmica proporcional à energia da voz
                    osc = 0.28 * self._voice_energy * math.sin(self._anim_phase * (3.2 + (i % 3) * 0.7) + i * 1.15)
                    target_b = min(1.0, max(0.14, rb + osc))
                else:
                    target_b = 0.06

                cur = self._smooth_bars[i]
                if target_b > cur:
                    self._smooth_bars[i] = cur + (target_b - cur) * 0.75
                else:
                    self._smooth_bars[i] = cur + (target_b - cur) * 0.35

            if is_speaking_now:
                self._ripple_phase += 0.16 + self._voice_energy * 0.24
        else:
            self._voice_energy *= 0.75
            self._smooth_bars = [b * 0.75 + 0.06 * 0.25 for b in self._smooth_bars]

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
        delay_ms = 16 if need_fast_fps else 80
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
        pw = int((32 + ep * 14) * scale)
        ph = int((84 + ep * 68) * scale)
        x0 = cx - pw // 2
        y0 = cy - ph // 2
        x1 = x0 + pw
        y1 = y0 + ph
        radius = pw // 2

        is_enabled = getattr(self, "tool_enabled", True)
        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_audio_mode = self.state == "recording_audio"

        # Paleta Nexbrand: Laranja Vivo + Bege Clarinho + Preto Grafite
        if is_rec:
            if is_audio_mode:
                c_primary = (239, 68, 68)
                c_secondary = self.CREAM_LIGHT
            else:
                c_primary = self.ORANGE_VIVID
                c_secondary = self.CREAM_LIGHT
        elif self.state == "processing":
            c_primary = self.ORANGE_VIVID
            c_secondary = self.CREAM_LIGHT
        elif self.state == "done":
            c_primary = self.CREAM_LIGHT
            c_secondary = self.ORANGE_VIVID
        elif self.state == "cancelled":
            c_primary = (239, 68, 68)
            c_secondary = self.CREAM_MUTED
        else:
            c_primary = self.ORANGE_VIVID if is_enabled else self.CREAM_MUTED
            c_secondary = self.CREAM_LIGHT

        # -----------------------------------------------------------------
        # 1. HALO EXTERNO REATIVO À VOZ (Laranja Vivo suave)
        # -----------------------------------------------------------------
        voice_boost = min(1.0, max(0.0, (self._voice_energy - 0.06) * 1.4)) if is_rec else 0.0
        breath = 0.5 + 0.5 * math.sin(self._anim_phase * (1.4 if is_rec else 0.6))

        if is_rec or self.state == "processing":
            for g_step in range(4, 0, -1):
                spread = int(g_step * (1.8 + voice_boost * 2.2) * scale)
                base_alpha = int(22 + voice_boost * 58 + breath * 10)
                g_alpha = max(3, int(base_alpha / (g_step * 0.9)))
                draw.rounded_rectangle(
                    [x0 - spread, y0 - spread, x1 + spread, y1 + spread],
                    radius=radius + spread,
                    fill=(c_primary[0], c_primary[1], c_primary[2], g_alpha),
                )

        # -----------------------------------------------------------------
        # 2. CÁPSULA PRETO GRAFITE + BORDA BEGE/LARANJA
        # -----------------------------------------------------------------
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=radius,
            fill=(18, 18, 17, 248),  # Preto Grafite #121211
        )

        # Filete interno sutil em Bege Clarinho translúcido
        inner_pad = int(2.0 * scale)
        draw.rounded_rectangle(
            [x0 + inner_pad, y0 + inner_pad, x1 - inner_pad, y1 - inner_pad],
            radius=max(2, radius - inner_pad),
            outline=(245, 240, 230, 18),
            width=int(1.0 * scale),
        )

        if is_rec:
            border_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, voice_boost * 0.45)
            border_alpha = 245
        elif self.state in ("processing", "done"):
            border_col = c_primary
            border_alpha = 230
        else:
            border_col = (72, 68, 62) if is_enabled else (90, 75, 50)
            border_alpha = 220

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
            # Ponto superior Laranja Vivo
            dot_y = y0 + int(15 * scale)
            dot_r = int(3.6 * scale)
            if is_enabled:
                p_alpha = int(50 + 55 * breath)
                draw.ellipse(
                    [cx - dot_r * 2, dot_y - dot_r * 2, cx + dot_r * 2, dot_y + dot_r * 2],
                    fill=(255, 90, 31, p_alpha),
                )
                draw.ellipse(
                    [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                    fill=(255, 90, 31, 255),
                )
            else:
                draw.ellipse(
                    [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                    fill=(168, 162, 150, 200),
                )

            # Centro: 3 barras verticais minimalistas em Bege Clarinho
            bar_w = int(2.4 * scale)
            bar_gap = int(3.6 * scale)
            heights = [7 * scale, 14 * scale, 7 * scale]
            xs = [cx - bar_w - bar_gap, cx, cx + bar_w + bar_gap]
            for idx_b, (bx, bh) in enumerate(zip(xs, heights)):
                col = (245, 240, 230, 240) if idx_b == 1 else (168, 162, 150, 200)
                if not is_enabled:
                    col = (110, 106, 97, 150)
                draw.rounded_rectangle(
                    [bx - bar_w // 2, cy - bh // 2, bx + bar_w // 2, cy + bh // 2],
                    radius=bar_w // 2,
                    fill=col,
                )

            # Base: Traço discreto Bege
            bot_y = y1 - int(14 * scale)
            pill_w = int(8 * scale)
            pill_h = int(2.2 * scale)
            draw.rounded_rectangle(
                [cx - pill_w // 2, bot_y - pill_h // 2, cx + pill_w // 2, bot_y + pill_h // 2],
                radius=pill_h // 2,
                fill=(168, 162, 150, 150),
            )

        elif is_rec:
            # --- TOPO: INDICADOR LARANJA VIVO + ONDA ACÚSTICA ---
            orb_y = y0 + int(17 * scale)
            base_orb_r = int((4.0 + voice_boost * 1.8) * scale)

            if voice_boost > 0.05:
                ripple_prog = self._ripple_phase % 1.0
                ripple_r = int(base_orb_r + ripple_prog * (7.0 + voice_boost * 5.0) * scale)
                ripple_alpha = int((1.0 - ripple_prog) * (90 + voice_boost * 120))
                if ripple_alpha > 8:
                    draw.ellipse(
                        [cx - ripple_r, orb_y - ripple_r, cx + ripple_r, orb_y + ripple_r],
                        outline=(255, 90, 31, ripple_alpha),
                        width=max(1, int(1.4 * scale)),
                    )

            halo_r = int(base_orb_r * 1.7)
            draw.ellipse(
                [cx - halo_r, orb_y - halo_r, cx + halo_r, orb_y + halo_r],
                fill=(255, 90, 31, int(95 + voice_boost * 120)),
            )
            orb_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, voice_boost * 0.55)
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

            # --- CENTRO: 9 BARRAS DE VOZ ULTRA-REATIVAS (Laranja Vivo -> Bege Clarinho) ---
            num_bars = 9
            bar_h = int(3.4 * scale)
            bar_gap = int(3.8 * scale)
            total_wave_h = num_bars * bar_h + (num_bars - 1) * bar_gap
            wave_top_y = cy - total_wave_h // 2 + int(5 * scale)

            max_half_w = (pw // 2) - int(4.5 * scale)
            min_half_w = int(2.6 * scale)  # Bem curtinha no silêncio para contraste máximo ao falar!

            for i in range(num_bars):
                lvl = self._smooth_bars[i] if i < len(self._smooth_bars) else 0.06
                lvl = min(1.0, max(0.06, lvl))

                bar_w_half = int(min_half_w + ((lvl - 0.06) / 0.94) * (max_half_w - min_half_w))
                by0 = wave_top_y + i * (bar_h + bar_gap)
                by1 = by0 + bar_h

                # Em silêncio: Bege escuro discreto; Falando: Laranja Vivo -> Bege Clarinho nos picos!
                if lvl < 0.14:
                    bar_rgb = (95, 90, 82)
                else:
                    t_col = min(1.0, (lvl - 0.14) / 0.72)
                    bar_rgb = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, t_col * 0.85)

                # Brilho laranja suave atrás das barras ativas
                if lvl > 0.20:
                    glow_pad = int(1.6 * scale)
                    draw.rounded_rectangle(
                        [cx - bar_w_half - glow_pad, by0 - glow_pad // 2, cx + bar_w_half + glow_pad, by1 + glow_pad // 2],
                        radius=(bar_h + glow_pad) // 2,
                        fill=(255, 90, 31, int(50 + lvl * 80)),
                    )

                draw.rounded_rectangle(
                    [cx - bar_w_half, by0, cx + bar_w_half, by1],
                    radius=bar_h // 2,
                    fill=(bar_rgb[0], bar_rgb[1], bar_rgb[2], 255),
                )

                # Núcleo central em Bege Clarinho puro quando a barra expande
                if lvl > 0.35:
                    core_w_half = max(int(1.8 * scale), int(bar_w_half * 0.55))
                    core_pad_y = max(1, int(0.7 * scale))
                    draw.rounded_rectangle(
                        [cx - core_w_half, by0 + core_pad_y, cx + core_w_half, by1 - core_pad_y],
                        radius=max(1, (bar_h - 2 * core_pad_y) // 2),
                        fill=(245, 240, 230, int(130 + lvl * 120)),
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

        elif self.state == "processing":
            spin_r = int(9.5 * scale)
            core_r = int((3.0 + 0.7 * breath) * scale)
            draw.ellipse(
                [cx - core_r * 2, cy - core_r * 2, cx + core_r * 2, cy + core_r * 2],
                fill=(255, 90, 31, 80),
            )
            draw.ellipse(
                [cx - core_r, cy - core_r, cx + core_r, cy + core_r],
                fill=(245, 240, 230, 255),
            )
            num_dots = 10
            for i in range(num_dots):
                ang = self._anim_phase * 2.2 + i * (2 * math.pi / num_dots)
                px = cx + int(spin_r * math.cos(ang))
                py = cy + int(spin_r * math.sin(ang))
                prog = (i + 1) / float(num_dots)
                alpha = int(45 + 210 * (prog ** 1.4))
                pr = int((1.4 + 1.5 * prog) * scale)
                dot_col = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, prog)
                draw.ellipse(
                    [px - pr, py - pr, px + pr, py + pr],
                    fill=(dot_col[0], dot_col[1], dot_col[2], alpha),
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
