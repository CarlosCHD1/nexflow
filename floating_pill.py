import math
import os
import time
import tkinter as tk
from typing import Callable, List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageTk

from platform_adapter import apply_pill_window_styles
from config import get_resource_path

TRANSPARENT_KEY = "#010101"


def _lerp_color(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


class FloatingPillOverlay:
    """
    Pílula Flutuante Nexbrand com 5 Etapas Visuais Inconfundíveis e Loop 60 FPS Blindado:
    1. NÃO ATIVO (Idle): Cápsula compacta escura em repouso, borda grafite apagada, sem animação.
    2. ATIVO EM SILÊNCIO (Gravando, sem voz): Cápsula expandida com borda Laranja Vivo acesa e botão REC
       no topo ativo, mas com as 9 barrinhas do centro 100% PARADAS e curtinhas aguardando sua voz.
    3. ATIVO FALANDO (Voz detectada): As 9 barrinhas oscilam continuamente para dentro e para fora
       em Laranja Vivo e Bege Clarinho no ritmo exato da fala (sem nunca travar!).
    4. PROCESSANDO (Carregando): As barrinhas somem e entra APENAS um anel minimalista girando no centro.
    5. CONCLUÍDO (Feito ✓): Ícone Check ✓ por 0.8s e retorno automático garantido para Não Ativo (Idle).
    """

    GRAPHITE_DARK = (18, 18, 17)       # #121211 Preto Grafite Profundo
    GRAPHITE_BORDER = (54, 51, 47)     # #36332F Borda Grafite
    ORANGE_VIVID = (255, 90, 31)       # #FF5A1F Laranja Vivo Nexbrand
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

        self._smooth_bars = [0.0] * 9
        self._voice_energy = 0.0
        self._is_speaking_now = False
        self._speaking_hold_until = 0.0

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

        self.width = 56
        self.height = 168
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

        self.win.update_idletasks()
        if self.visibility_mode == "always":
            self.win.deiconify()
        self._apply_non_activating()

        self._tick()

    def _apply_non_activating(self) -> None:
        try:
            apply_pill_window_styles(self.win, TRANSPARENT_KEY)
        except Exception:
            pass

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
        self._render_frame()

    def set_state(self, state: str, status_text: str = "", auto_revert_s: float = 0.0) -> None:
        self.state = state
        self.status_text = status_text
        if auto_revert_s > 0:
            self._state_until = time.perf_counter() + auto_revert_s
        else:
            self._state_until = 0.0

        if state not in ("recording_hold", "recording_locked", "recording_audio"):
            self._smooth_bars = [0.0] * 9
            self._voice_energy = 0.0
            self._is_speaking_now = False
            self._speaking_hold_until = 0.0

        if state == "idle" and self.visibility_mode == "active_only":
            self.win.withdraw()
        else:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._apply_non_activating()
            self._render_frame()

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
        else:
            # Se clicar na pílula em idle ou mesmo se estiver exibindo 'done', abre a janela
            if self.state in ("done", "cancelled"):
                self.set_state("idle")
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
        self.set_state("done", "✓ Pílula aqui!", auto_revert_s=1.2)
        self.on_position_changed(self.pos_x, self.pos_y)

    def _tick(self) -> None:
        delay_ms = 20
        try:
            now = time.perf_counter()
            if self._state_until > 0 and now >= self._state_until:
                self._state_until = 0.0
                self.set_state("idle")

            is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
            is_active = self.state != "idle"
            delay_ms = 18 if is_active else 100

            self._anim_phase += 0.26 if is_active else 0.05

            if is_rec:
                raw_bars = self.get_waveform_bars()
                direct_lvl = self.get_voice_level() if self.get_voice_level else 0.0
                n_bars = len(self._smooth_bars)

                # Hold de 140ms entre sílabas para a animação não piscar entre consoantes rápidas
                if direct_lvl > 0.04:
                    self._speaking_hold_until = now + 0.14
                    self._is_speaking_now = True
                    self._voice_energy = max(0.35, 0.30 * self._voice_energy + 0.70 * direct_lvl)
                elif now < self._speaking_hold_until:
                    self._is_speaking_now = True
                    self._voice_energy = max(0.25, self._voice_energy * 0.85)
                else:
                    self._is_speaking_now = False
                    self._voice_energy = 0.0

                for i in range(n_bars):
                    if self._is_speaking_now:
                        rb = raw_bars[i] if i < len(raw_bars) else 0.45
                        # Oscilação harmônica viva por barra: varia entre 25% e 100% da largura continuamente!
                        osc = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(self._anim_phase * (3.2 + (i % 3) * 1.1) + i * 1.3))
                        base_amp = min(1.0, max(0.38, 0.45 * rb + 0.55 * self._voice_energy))
                        target_b = min(0.98, max(0.18, base_amp * osc))
                        self._smooth_bars[i] = 0.25 * self._smooth_bars[i] + 0.75 * target_b
                    else:
                        # Silêncio: barras ficam 100% PARADAS no zero!
                        self._smooth_bars[i] = 0.0
            else:
                self._is_speaking_now = False
                self._voice_energy = 0.0
                self._smooth_bars = [0.0] * 9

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

            self._render_frame()
        except Exception as e:
            print(f"[Pill] Aviso no tick: {e}")
        finally:
            try:
                self.root.after(delay_ms, self._tick)
            except Exception:
                pass

    def _present_rgba_image(self, final_img: Image.Image) -> None:
        """
        Renderiza no Canvas do Tkinter com supersampling 3x e alpha-compositing limpo sobre #121211.
        100% imune a travamentos de UpdateLayeredWindow/DWM e atualiza a 60 FPS garantidos!
        """
        dark_matte = Image.new("RGBA", (self.width, self.height), (18, 18, 17, 255))
        composited = Image.alpha_composite(dark_matte, final_img).convert("RGB")
        bg_img = Image.new("RGB", (self.width, self.height), (1, 1, 1))
        mask = final_img.split()[3].point(lambda a: 255 if a > 60 else 0)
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

        is_enabled = getattr(self, "tool_enabled", True)
        is_rec = self.state in ("recording_hold", "recording_locked", "recording_audio")
        is_proc = self.state == "processing"

        # =================================================================
        # ETAPA 1: NÃO ATIVO / REPOUSO (Pílula Compacta Escura Estática)
        # =================================================================
        if self.state == "idle":
            pw = int(30 * scale)
            ph = int(76 * scale)
            x0, y0 = cx - pw // 2, cy - ph // 2
            x1, y1 = x0 + pw, y0 + ph
            radius = pw // 2

            draw.rounded_rectangle(
                [x0, y0, x1, y1],
                radius=radius,
                fill=(18, 18, 17, 255),
                outline=(56, 53, 49, 255),
                width=int(1.6 * scale),
            )

            # Ponto superior discreto apagado (cinza-bege) indicando "Não Ativo"
            dot_y = y0 + int(15 * scale)
            dot_r = int(3.2 * scale)
            draw.ellipse(
                [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
                fill=(110, 105, 96, 255) if is_enabled else (90, 75, 50, 255),
            )

            # 3 traços verticais estáticos discretos no centro
            bar_w = int(2.2 * scale)
            bar_gap = int(3.4 * scale)
            heights = [6 * scale, 12 * scale, 6 * scale]
            xs = [cx - bar_w - bar_gap, cx, cx + bar_w + bar_gap]
            for bx, bh in zip(xs, heights):
                draw.rounded_rectangle(
                    [bx - bar_w // 2, cy - bh // 2, bx + bar_w // 2, cy + bh // 2],
                    radius=bar_w // 2,
                    fill=(135, 130, 120, 255),
                )

        # =================================================================
        # ETAPA 2 & 3: ATIVO GRAVANDO
        # - Silêncio: Borda Laranja + Botão REC aceso + Barrinhas 100% PARADAS no centro
        # - Falando: Barrinhas movendo-se intensamente com cada sílaba!
        # =================================================================
        elif is_rec:
            pw = int(46 * scale)
            ph = int(152 * scale)
            x0, y0 = cx - pw // 2, cy - ph // 2
            x1, y1 = x0 + pw, y0 + ph
            radius = pw // 2

            # Corpo Preto Grafite com BORDA LARANJA VIVO ACESA (mostrando que está ATIVO!)
            draw.rounded_rectangle(
                [x0, y0, x1, y1],
                radius=radius,
                fill=(18, 18, 17, 255),
                outline=(255, 90, 31, 255),
                width=int(2.2 * scale),
            )

            # TOPO: Botão REC Laranja Vivo ACESO
            orb_y = y0 + int(17 * scale)
            orb_r = int(5.0 * scale)
            draw.ellipse(
                [cx - orb_r, orb_y - orb_r, cx + orb_r, orb_y + orb_r],
                fill=(255, 90, 31, 255),
            )
            if self._is_speaking_now:
                in_r = int(2.2 * scale)
                draw.ellipse(
                    [cx - in_r, orb_y - in_r, cx + in_r, orb_y + in_r],
                    fill=(245, 240, 230, 255),
                )

            # Cronômetro digital
            dur = int(self.get_recording_duration())
            mins, secs = divmod(dur, 60)
            time_str = f"{secs}s" if mins == 0 else f"{mins}:{secs:02d}"
            timer_y = y0 + int(34 * scale)
            try:
                bbox = draw.textbbox((0, 0), time_str, font=self._timer_font)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                draw.text(
                    (cx - tw // 2, timer_y - th // 2),
                    time_str,
                    font=self._timer_font,
                    fill=(245, 240, 230, 255),
                )
            except Exception:
                pass

            # CENTRO: 9 BARRINHAS DE VOZ
            num_bars = 9
            bar_h = int(3.6 * scale)
            bar_gap = int(3.8 * scale)
            total_wave_h = num_bars * bar_h + (num_bars - 1) * bar_gap
            wave_top_y = cy - total_wave_h // 2 + int(5 * scale)

            max_half_w = (pw // 2) - int(4.5 * scale)
            min_half_w = int(3.0 * scale)

            for i in range(num_bars):
                lvl = self._smooth_bars[i] if i < len(self._smooth_bars) else 0.0
                by0 = wave_top_y + i * (bar_h + bar_gap)
                by1 = by0 + bar_h

                if not self._is_speaking_now or lvl <= 0.02:
                    # Silêncio: barrinha curta e 100% imóvel no centro
                    draw.rounded_rectangle(
                        [cx - min_half_w, by0, cx + min_half_w, by1],
                        radius=bar_h // 2,
                        fill=(95, 90, 82, 255),
                    )
                else:
                    # Falando: expande e oscila intensamente em Laranja Vivo -> Bege Clarinho!
                    bar_w_half = int(min_half_w + lvl * (max_half_w - min_half_w))
                    bar_rgb = _lerp_color(self.ORANGE_VIVID, self.CREAM_LIGHT, min(1.0, lvl * 0.85))
                    draw.rounded_rectangle(
                        [cx - bar_w_half, by0, cx + bar_w_half, by1],
                        radius=bar_h // 2,
                        fill=(bar_rgb[0], bar_rgb[1], bar_rgb[2], 255),
                    )

            # BASE: Botão Cancelar (×)
            btn_y = y1 - int(17 * scale)
            btn_r = int(7.5 * scale)
            draw.ellipse(
                [cx - btn_r, btn_y - btn_r, cx + btn_r, btn_y + btn_r],
                fill=(34, 33, 30, 255),
                outline=(80, 76, 70, 255),
                width=max(1, int(1.0 * scale)),
            )
            off = int(2.6 * scale)
            draw.line([cx - off, btn_y - off, cx + off, btn_y + off], fill=(245, 240, 230, 255), width=int(1.8 * scale))
            draw.line([cx - off, btn_y + off, cx + off, btn_y - off], fill=(245, 240, 230, 255), width=int(1.8 * scale))

        # =================================================================
        # ETAPA 4: PROCESSANDO (Ícone Minimalista Único de Carregando no Centro — Sem Barrinhas!)
        # =================================================================
        elif is_proc:
            pw = int(38 * scale)
            ph = int(88 * scale)
            x0, y0 = cx - pw // 2, cy - ph // 2
            x1, y1 = x0 + pw, y0 + ph
            radius = pw // 2

            draw.rounded_rectangle(
                [x0, y0, x1, y1],
                radius=radius,
                fill=(18, 18, 17, 255),
                outline=(245, 240, 230, 255),
                width=int(1.8 * scale),
            )

            ring_r = int(10.5 * scale)
            bbox_ring = [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r]
            draw.ellipse(
                bbox_ring,
                outline=(52, 49, 45, 255),
                width=int(2.4 * scale),
            )
            start_deg = int((self._anim_phase * 95) % 360)
            draw.arc(
                bbox_ring,
                start=start_deg,
                end=start_deg + 115,
                fill=(255, 90, 31, 255),
                width=int(2.8 * scale),
            )

        # =================================================================
        # ETAPA 5: PROCESSOU / CONCLUÍDO (Checkmark ✓ Minimalista)
        # =================================================================
        elif self.state in ("done", "cancelled"):
            is_ok = self.state == "done"
            pw = int(38 * scale)
            ph = int(88 * scale)
            x0, y0 = cx - pw // 2, cy - ph // 2
            x1, y1 = x0 + pw, y0 + ph
            radius = pw // 2

            border_c = (255, 90, 31, 255) if is_ok else (239, 68, 68, 255)
            draw.rounded_rectangle(
                [x0, y0, x1, y1],
                radius=radius,
                fill=(18, 18, 17, 255),
                outline=border_c,
                width=int(1.8 * scale),
            )

            badge_r = int(11.0 * scale)
            draw.ellipse(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                fill=(255, 90, 31, 255) if is_ok else (45, 25, 25, 255),
            )
            if is_ok:
                p1 = (cx - int(5.0 * scale), cy + int(0.5 * scale))
                p2 = (cx - int(1.2 * scale), cy + int(4.5 * scale))
                p3 = (cx + int(5.5 * scale), cy - int(3.5 * scale))
                draw.line([p1, p2], fill=(245, 240, 230, 255), width=int(2.5 * scale))
                draw.line([p2, p3], fill=(245, 240, 230, 255), width=int(2.5 * scale))
            else:
                off = int(4.2 * scale)
                draw.line([cx - off, cy - off, cx + off, cy + off], fill=(239, 68, 68, 255), width=int(2.2 * scale))
                draw.line([cx - off, cy + off, cx + off, cy - off], fill=(239, 68, 68, 255), width=int(2.2 * scale))

        final_img = img.resize((self.width, self.height), Image.Resampling.LANCZOS)
        self._present_rgba_image(final_img)
