import ctypes
from ctypes import wintypes
import io
import threading
import time
import wave
from typing import List, Dict, Optional, Tuple, Callable
import numpy as np

import platform

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    winmm = ctypes.windll.winmm
else:
    winmm = None

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001
WHDR_PREPARED = 0x00000002


if IS_WINDOWS:
    class WAVEINCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]

    class WAVEFORMATEX(ctypes.Structure):
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    class WAVEHDR(ctypes.Structure):
        _fields_ = [
            ("lpData", ctypes.c_char_p),
            ("dwBufferLength", wintypes.DWORD),
            ("dwBytesRecorded", wintypes.DWORD),
            ("dwUser", ctypes.c_size_t),
            ("dwFlags", wintypes.DWORD),
            ("dwLoops", wintypes.DWORD),
            ("lpNext", ctypes.c_void_p),
            ("reserved", ctypes.c_size_t),
        ]
else:
    class WAVEINCAPSW:
        pass
    class WAVEFORMATEX:
        pass
    class WAVEHDR:
        pass


def list_microphones() -> List[Dict[str, any]]:
    """Lista todos os microfones disponíveis no sistema."""
    devices = [{"id": -1, "name": "Automático Inteligente (Detecta o microfone ativo)"}]
    if not IS_WINDOWS or winmm is None:
        return devices
    try:
        num = winmm.waveInGetNumDevs()
        for i in range(num):
            caps = WAVEINCAPSW()
            res = winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps))
            if res == 0:
                devices.append({"id": i, "name": caps.szPname.strip()})
    except Exception as e:
        print(f"[Audio] Erro ao listar microfones: {e}")
    return devices


class _SingleDeviceStream:
    """Captura áudio de 1 dispositivo WinMM específico com medição contínua de energia vocal."""

    def __init__(self, dev_id: int, sample_rate: int, chunk_bytes: int, num_buffers: int, channels: int = 1, dev_name: str = ""):
        self.dev_id = dev_id
        self.dev_name = dev_name
        self.sample_rate = sample_rate
        self.channels = channels
        self.hwi = ctypes.c_void_p()
        self.buffers = []
        self.headers = []
        self.chunks: List[bytes] = []
        self.rms_history: List[float] = []
        self.idx = 0
        self.opened = False
        self.max_rms = 0.0

        wfx = WAVEFORMATEX(
            WAVE_FORMAT_PCM,
            channels,
            sample_rate,
            sample_rate * channels * 2,
            channels * 2,
            16,
            0,
        )
        res = winmm.waveInOpen(ctypes.byref(self.hwi), dev_id, ctypes.byref(wfx), 0, 0, 0)
        if res != 0:
            return

        self.opened = True
        for _ in range(num_buffers):
            buf = ctypes.create_string_buffer(chunk_bytes)
            hdr = WAVEHDR(
                ctypes.cast(buf, ctypes.c_char_p),
                chunk_bytes,
                0,
                0,
                0,
                0,
                None,
                0,
            )
            winmm.waveInPrepareHeader(self.hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            winmm.waveInAddBuffer(self.hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.buffers.append(buf)
            self.headers.append(hdr)

        winmm.waveInStart(self.hwi)

    def poll(self) -> Optional[bytes]:
        if not self.opened:
            return None
        latest_slice = None
        while True:
            hdr = self.headers[self.idx]
            if hdr.dwFlags & WHDR_DONE:
                recorded = hdr.dwBytesRecorded
                if recorded > 0:
                    raw_slice = self.buffers[self.idx].raw[:recorded]
                    self.chunks.append(raw_slice)
                    latest_slice = raw_slice
                    arr = np.frombuffer(raw_slice, dtype=np.int16).astype(np.float32) / 32768.0
                    if arr.size > 0:
                        arr_centered = arr - float(np.mean(arr))
                        rms = float(np.sqrt(np.mean(arr_centered * arr_centered)))
                        self.rms_history.append(rms)
                        if rms > self.max_rms:
                            self.max_rms = rms
                hdr.dwFlags &= ~WHDR_DONE
                hdr.dwBytesRecorded = 0
                winmm.waveInAddBuffer(self.hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self.idx = (self.idx + 1) % len(self.headers)
            else:
                break
        return latest_slice

    def get_voice_score(self) -> float:
        """
        Calcula a pontuação real de voz sustentada (percentil 88 + energia acima do piso de ruído),
        evitando escolher um microfone mudo que teve apenas 1 estalo/clique isolado.
        """
        if not self.rms_history:
            return 0.0
        arr = np.array(self.rms_history, dtype=np.float32)
        p88 = float(np.percentile(arr, 88))
        p20 = float(np.percentile(arr, 20))
        active_frames = int(np.sum(arr > max(0.00045, p20 * 1.75)))
        activity_bonus = min(1.35, 1.0 + (active_frames / max(1, len(self.rms_history))) * 0.5)
        # Bônus leve para microfones dedicados principais (não-webcam / não-mixer mudo)
        name_lower = self.dev_name.lower()
        dev_weight = 1.0
        if "fifine microphone" in name_lower:
            dev_weight = 1.18
        elif "smartcam" in name_lower or "webcam" in name_lower:
            dev_weight = 0.88
        return p88 * activity_bonus * dev_weight

    def close(self) -> None:
        if not self.opened:
            return
        self.opened = False
        try:
            winmm.waveInStop(self.hwi)
            winmm.waveInReset(self.hwi)
            for i in range(len(self.headers)):
                idx = (self.idx + i) % len(self.headers)
                hdr = self.headers[idx]
                if hdr.dwBytesRecorded > 0:
                    raw_slice = self.buffers[idx].raw[: hdr.dwBytesRecorded]
                    self.chunks.append(raw_slice)
                    hdr.dwBytesRecorded = 0
            for hdr in self.headers:
                winmm.waveInUnprepareHeader(self.hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            winmm.waveInClose(self.hwi)
        except Exception:
            pass


def _enhance_speech_dsp(audio_float32: np.ndarray, sample_rate: int, is_dictation: bool = True) -> np.ndarray:
    """
    Pipeline DSP de baixíssima latência para máxima precisão no Whisper:
    1. Remoção de DC Offset.
    2. Filtro High-Pass (~80Hz) para remover ruído grave de mesa, vento/pop e hum de 60Hz.
    3. Trim inteligente de silêncio morto nas pontas preservando 140ms de margem acústica.
    4. Normalização dinâmica com soft-knee para absorver até falas baixas com clareza cristalina.
    """
    if audio_float32.size == 0:
        return audio_float32

    # 1. Remove DC offset
    x = audio_float32 - float(np.mean(audio_float32))

    # 2. Filtro High-Pass suave (~80 Hz) no modo ditado para limpar graves/ruído mecânico
    if is_dictation and x.size > 320:
        # Diferença de alta frequência + suavização (remove frequências < 75 Hz sem distorcer formantes vocais)
        win_len = max(3, int(sample_rate / 110))
        if win_len % 2 == 0:
            win_len += 1
        kernel = np.ones(win_len, dtype=np.float32) / float(win_len)
        low_trend = np.convolve(x, kernel, mode="same")
        x = x - 0.88 * low_trend

    # 3. Trim inteligente de silêncio extremo nas bordas (apenas para ditado)
    if is_dictation and x.size > int(sample_rate * 0.45):
        frame_len = int(sample_rate * 0.02)  # janelas de 20ms
        n_frames = x.size // frame_len
        if n_frames > 6:
            framed = x[: n_frames * frame_len].reshape(n_frames, frame_len)
            frame_rms = np.sqrt(np.mean(framed * framed, axis=1))
            peak_rms = float(np.max(frame_rms))
            noise_floor = float(np.percentile(frame_rms, 15))
            thresh = max(0.00038, min(peak_rms * 0.14, noise_floor * 2.0))
            voice_indices = np.where(frame_rms >= thresh)[0]
            if voice_indices.size > 0:
                pad_frames = 7  # 140ms de folga antes e depois da voz
                start_f = max(0, int(voice_indices[0]) - pad_frames)
                end_f = min(n_frames, int(voice_indices[-1]) + pad_frames + 1)
                start_sample = start_f * frame_len
                end_sample = min(x.size, end_f * frame_len + frame_len)
                if end_sample - start_sample >= int(sample_rate * 0.22):
                    x = x[start_sample:end_sample]

    # 4. Normalização dinâmica inteligente com proteção contra clipping (Soft-Limiter)
    peak = float(np.max(np.abs(x))) if x.size > 0 else 0.0
    if is_dictation:
        if 0.00025 < peak < 0.78:
            # Amplifica vozes baixas/médias para faixa ideal do Whisper (-1.5 dBFS)
            target_gain = min(22.0, 0.84 / peak)
            x = x * target_gain
            # Soft-clipping suave caso algum pico isolado ultrapasse 0.92
            x = np.tanh(x * 1.05) * 0.94
    else:
        if 0.004 < peak < 0.50:
            gain = min(3.5, 0.86 / peak)
            x = np.clip(x * gain, -1.0, 1.0)

    return np.clip(x, -1.0, 1.0).astype(np.float32)


class AudioRecorder:
    """
    Gravador de áudio multi-microfone de altíssima precisão e baixíssima latência (16kHz Ditado / 48kHz Studio).
    - Prioriza abertura instantânea (< 5ms) do microfone principal e mantém pós-captura (post-roll)
      para nunca cortar a primeira nem a última sílaba da fala.
    - Fornece espectro harmônico de 9 bandas com física fluida para animação a 60 FPS na pílula.
    """

    SAMPLE_RATE = 16000
    CHANNELS = 1
    BITS_PER_SAMPLE = 16
    CHUNK_DURATION_MS = 30
    NUM_BUFFERS = 32

    def __init__(self, on_auto_silence_stop: Optional[Callable[[], None]] = None):
        self.on_auto_silence_stop = on_auto_silence_stop
        self.is_recording = False
        self.auto_stop_on_silence = True
        self.active_sample_rate = 16000
        self.active_channels = 1
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._best_pcm_bytes: bytes = b""
        self._start_time: float = 0.0
        self._preferred_auto_dev_id: Optional[int] = None
        self._rolling_peak_rms: float = 0.006
        self._ambient_noise_rms: float = 0.00030
        self._bar_phases: List[float] = [i * 0.7 for i in range(9)]
        self.current_level: float = 0.0
        self.peak_level: float = 0.0
        self.waveform_bars: List[float] = [0.06] * 9
        self.active_mic_name: str = ""

    def start(
        self,
        device_id: int = -1,
        allow_auto_silence_stop: bool = True,
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> bool:
        with self._lock:
            if self.is_recording:
                return True
            self.active_sample_rate = sample_rate
            self.active_channels = channels
            self._best_pcm_bytes = b""
            self.current_level = 0.0
            self.peak_level = 0.0
            self.waveform_bars = [0.08] * 9
            self.is_recording = True
            self.auto_stop_on_silence = allow_auto_silence_stop
            self._start_time = time.perf_counter()

        self._thread = threading.Thread(
            target=self._record_loop,
            args=(device_id, sample_rate, channels),
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> Tuple[np.ndarray, bytes, float]:
        with self._lock:
            if not self.is_recording:
                return np.array([], dtype=np.float32), b"", 0.0
            # Post-roll de 60ms para garantir absorção completa da última sílaba falada
            elapsed = time.perf_counter() - self._start_time

        if elapsed > 0.12:
            time.sleep(0.055)

        with self._lock:
            self.is_recording = False

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

        raw_pcm = self._best_pcm_bytes
        self.current_level = 0.0
        self.peak_level = 0.0
        self.waveform_bars = [0.08] * 9

        if not raw_pcm:
            return np.array([], dtype=np.float32), b"", 0.0

        samples_int16 = np.frombuffer(raw_pcm, dtype=np.int16)
        audio_float32 = samples_int16.astype(np.float32) / 32768.0

        is_dictation = self.active_sample_rate <= 16000
        audio_float32 = _enhance_speech_dsp(
            audio_float32,
            sample_rate=self.active_sample_rate,
            is_dictation=is_dictation,
        )

        samples_int16 = (audio_float32 * 32767.0).astype(np.int16)
        raw_pcm = samples_int16.tobytes()

        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wf:
            wf.setnchannels(self.active_channels)
            wf.setsampwidth(2)
            wf.setframerate(self.active_sample_rate)
            wf.writeframes(raw_pcm)

        actual_duration = len(samples_int16) / float(self.active_sample_rate * self.active_channels)
        return audio_float32, wav_io.getvalue(), actual_duration

    def cancel(self) -> None:
        with self._lock:
            self.is_recording = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.8)
        self._best_pcm_bytes = b""
        self.current_level = 0.0
        self.peak_level = 0.0
        self.waveform_bars = [0.08] * 9

    def get_duration(self) -> float:
        if not self.is_recording:
            return 0.0
        return max(0.0, time.perf_counter() - self._start_time)

    def _record_loop(self, device_id: int, sample_rate: int = 16000, channels: int = 1) -> None:
        chunk_bytes = int((sample_rate * self.CHUNK_DURATION_MS // 1000) * 2 * channels)

        streams: List[_SingleDeviceStream] = []
        num_devs = winmm.waveInGetNumDevs() if winmm else 0

        dev_names: Dict[int, str] = {}
        for i in range(num_devs):
            caps = WAVEINCAPSW()
            if winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                dev_names[i] = caps.szPname.strip()

        if 0 <= device_id < num_devs:
            st = _SingleDeviceStream(device_id, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, dev_names.get(device_id, ""))
            if st.opened:
                streams.append(st)

        # Modo Automático Inteligente (-1): abre primeiro o microfone preferido/dedicado para latência ~0ms
        if not streams and num_devs > 0:
            ordered_ids = list(range(num_devs))
            ordered_ids.sort(
                key=lambda d: (
                    0 if d == self._preferred_auto_dev_id else (1 if "fifine microphone" in dev_names.get(d, "").lower() else 2)
                )
            )
            for d_id in ordered_ids:
                st = _SingleDeviceStream(d_id, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, dev_names.get(d_id, ""))
                if st.opened:
                    streams.append(st)

        if not streams and winmm:
            st = _SingleDeviceStream(WAVE_MAPPER, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, "Mapper")
            if st.opened:
                streams.append(st)

        if not streams:
            self.is_recording = False
            return

        noise_floor = 0.00030
        has_spoken = False
        speech_frames = 0
        last_voice_time = time.perf_counter()
        triggered_auto_stop = False

        try:
            while self.is_recording:
                best_slice = None
                best_slice_rms = -1.0

                for st in streams:
                    sl = st.poll()
                    if sl is not None:
                        arr = np.frombuffer(sl, dtype=np.int16).astype(np.float32) / 32768.0
                        if arr.size > 0:
                            arr_c = arr - float(np.mean(arr))
                            rms = float(np.sqrt(np.mean(arr_c * arr_c)))
                        else:
                            rms = 0.0
                        if rms > best_slice_rms:
                            best_slice_rms = rms
                            best_slice = sl

                if best_slice is not None:
                    self._update_levels(best_slice)
                    now = time.perf_counter()
                    elapsed_total = now - self._start_time

                    if elapsed_total < 0.18 and not has_spoken:
                        noise_floor = max(0.00018, min(0.0040, 0.70 * noise_floor + 0.30 * best_slice_rms))
                        self._ambient_noise_rms = noise_floor

                    voice_threshold = max(0.00055, noise_floor * 2.1)
                    if best_slice_rms >= voice_threshold:
                        speech_frames += 1
                        last_voice_time = now
                        if speech_frames >= 2:  # ~60ms de voz real
                            has_spoken = True
                    else:
                        if (
                            self.auto_stop_on_silence
                            and has_spoken
                            and not triggered_auto_stop
                            and (now - last_voice_time) >= 1.35
                            and elapsed_total >= 1.5
                        ):
                            triggered_auto_stop = True
                            if self.on_auto_silence_stop:
                                threading.Thread(target=self.on_auto_silence_stop, daemon=True).start()
                                break
                else:
                    time.sleep(0.008)
        finally:
            # Drena últimos buffers pendentes antes de fechar
            for st in streams:
                st.poll()
            best_stream = max(streams, key=lambda s: s.get_voice_score()) if streams else None
            if best_stream and best_stream.chunks:
                self._best_pcm_bytes = b"".join(best_stream.chunks)
                if best_stream.dev_id >= 0:
                    self._preferred_auto_dev_id = best_stream.dev_id
                    self.active_mic_name = best_stream.dev_name
            for st in streams:
                st.close()

    def _update_levels(self, raw_slice: bytes) -> None:
        try:
            arr = np.frombuffer(raw_slice, dtype=np.int16).astype(np.float32) / 32768.0
            if arr.size == 0:
                return
            arr = arr - float(np.mean(arr))
            rms = float(np.sqrt(np.mean(arr * arr)))

            # Controle Automático de Ganho Visual Ultra-Sensível (AGC):
            # Calibrado para o piso real do Fifine Microphone (~0.00023 em silêncio),
            # garantindo que qualquer fala (mesmo suave, a partir de 0.00042) movimente as barras com vigor!
            noise_gate = max(0.00038, min(0.0022, self._ambient_noise_rms * 1.65))
            if rms > noise_gate:
                self._rolling_peak_rms = max(rms, self._rolling_peak_rms * 0.94 + rms * 0.06)
                self._rolling_peak_rms = max(0.0020, min(0.18, self._rolling_peak_rms))
                denom = max(0.0010, (self._rolling_peak_rms - noise_gate) * 0.65)
                rel_rms = min(1.0, max(0.0, (rms - noise_gate) / denom))
                norm_level = min(1.0, max(0.28, pow(rel_rms, 0.48) * 1.15))
            else:
                self._rolling_peak_rms = max(0.0022, self._rolling_peak_rms * 0.985)
                norm_level = 0.0

            if norm_level > self.current_level:
                self.current_level = 0.78 * norm_level + 0.22 * self.current_level
            else:
                self.current_level = 0.32 * norm_level + 0.68 * self.current_level

            self.peak_level = max(self.current_level, self.peak_level * 0.90)

            if arr.size >= 64:
                # Combina envelope temporal de 9 fatias do chunk + espectro FFT vocal
                # Isso garante que CADA sílaba falada gere movimento vivo e distinto nas 9 barras!
                time_slices = np.array_split(np.abs(arr), 9)
                slice_peaks = [float(np.mean(s)) if s.size > 0 else 0.0 for s in time_slices]
                max_sp = max(slice_peaks) if slice_peaks else 0.001

                windowed = arr * np.hanning(arr.size)
                fft_mag = np.abs(np.fft.rfft(windowed))
                max_bin = min(len(fft_mag), max(18, int(len(fft_mag) * 0.45)))
                bands = np.array_split(fft_mag[1:max_bin], 9)
                band_vals = [float(np.mean(b)) if b.size > 0 else 0.0 for b in bands]
                max_bv = max(band_vals) if band_vals else 0.001

                # Perfil simétrico (centro mais forte, pontas elegantes)
                envelope_weights = [0.58, 0.76, 0.94, 1.10, 1.22, 1.10, 0.94, 0.76, 0.58]
                new_bars = []

                for i in range(9):
                    if norm_level <= 0.03:
                        new_bars.append(0.06)
                    else:
                        t_comp = (slice_peaks[i] / max(0.0005, max_sp)) if max_sp > 0 else 0.0
                        f_comp = (band_vals[i] / max(0.001, max_bv)) if max_bv > 0 else 0.0
                        mix = (0.55 * t_comp + 0.45 * f_comp) * norm_level * envelope_weights[i]
                        bar_h = min(1.0, max(0.08, pow(max(0.0, mix), 0.62)))
                        new_bars.append(bar_h)

                updated = []
                for nb, ob in zip(new_bars, self.waveform_bars):
                    if nb >= ob:
                        updated.append(0.80 * nb + 0.20 * ob)
                    else:
                        updated.append(0.38 * nb + 0.62 * ob)
                self.waveform_bars = updated
        except Exception:
            pass
