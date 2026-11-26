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
        self.ema_rms = 0.0
        self.last_rms = 0.0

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
                        self.last_rms = rms
                        self.ema_rms = 0.65 * rms + 0.35 * self.ema_rms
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
        if not self.rms_history:
            return 0.0
        arr = np.array(self.rms_history, dtype=np.float32)
        p88 = float(np.percentile(arr, 88))
        p20 = float(np.percentile(arr, 20))
        active_frames = int(np.sum(arr > max(0.00040, p20 * 1.7)))
        activity_bonus = min(1.4, 1.0 + (active_frames / max(1, len(self.rms_history))) * 0.55)
        name_lower = self.dev_name.lower()
        dev_weight = 1.0
        if "fifine microphone" in name_lower:
            dev_weight = 1.25
        elif "smartcam" in name_lower or "webcam" in name_lower:
            dev_weight = 0.85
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
    Pipeline DSP fiel que NUNCA corta palavras nas bordas:
    1. Remoção de DC Offset.
    2. Filtro High-Pass (~75Hz) para limpar ruídos graves mecânicos sem afetar a voz.
    3. Margem silenciosa de segurança de 80ms no início e fim para o Whisper decodificar 100% dos fonemas.
    4. Normalização dinâmica com soft-knee para que mesmo sílabas baixas sejam transcritas.
    """
    if audio_float32.size == 0:
        return audio_float32

    # 1. Remove DC offset
    x = audio_float32 - float(np.mean(audio_float32))

    # 2. Filtro High-Pass suave (~75 Hz) no modo ditado
    if is_dictation and x.size > 320:
        win_len = max(3, int(sample_rate / 105))
        if win_len % 2 == 0:
            win_len += 1
        kernel = np.ones(win_len, dtype=np.float32) / float(win_len)
        low_trend = np.convolve(x, kernel, mode="same")
        x = x - 0.85 * low_trend

    # 3. Normalização dinâmica inteligente (NUNCA recorta o início nem o fim do áudio para não comer palavras!)
    peak = float(np.max(np.abs(x))) if x.size > 0 else 0.0
    if is_dictation:
        if 0.00022 < peak < 0.80:
            target_gain = min(24.0, 0.85 / peak)
            x = x * target_gain
            x = np.tanh(x * 1.05) * 0.94
        # Adiciona 60ms de acolchoamento acústico suave no início e no fim para o Whisper não perder a 1ª ou última palavra
        pad_samples = int(sample_rate * 0.06)
        x = np.concatenate([
            np.zeros(pad_samples, dtype=np.float32),
            x,
            np.zeros(pad_samples, dtype=np.float32),
        ])
    else:
        if 0.004 < peak < 0.50:
            gain = min(3.5, 0.86 / peak)
            x = np.clip(x * gain, -1.0, 1.0)

    return np.clip(x, -1.0, 1.0).astype(np.float32)


class AudioRecorder:
    """
    Gravador de áudio de precisão integral (Zero-Clip) e medidor visual 100% acoplado à voz real:
    - Abre imediatamente o microfone principal para não perder o primeiro fonema, e abre os secundários
      apenas depois que o principal já está capturando!
    - Sincroniza `waveform_bars` exclusivamente com o microfone líder que está captando a voz,
      impedindo que microfones secundários mudos zerem a animação das barras enquanto você fala.
    """

    SAMPLE_RATE = 16000
    CHANNELS = 1
    BITS_PER_SAMPLE = 16
    CHUNK_DURATION_MS = 25  # 40 Hz de taxa de atualização nativa do hardware
    NUM_BUFFERS = 40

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
        self._rolling_peak_rms: float = 0.0055
        self._ambient_noise_rms: float = 0.00026
        self.current_level: float = 0.0
        self.peak_level: float = 0.0
        self.is_voice_active: bool = False
        self.waveform_bars: List[float] = [0.05] * 9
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
            self.is_voice_active = False
            self.waveform_bars = [0.05] * 9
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
            elapsed = time.perf_counter() - self._start_time

        # Post-roll de 90ms para garantir que a última palavra jamais seja comida ao soltar o Control!
        if elapsed > 0.10:
            time.sleep(0.090)

        with self._lock:
            self.is_recording = False

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

        raw_pcm = self._best_pcm_bytes
        self.current_level = 0.0
        self.peak_level = 0.0
        self.is_voice_active = False
        self.waveform_bars = [0.05] * 9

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
        self.is_voice_active = False
        self.waveform_bars = [0.05] * 9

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

        # No modo Automático (-1):
        # Se já sabemos qual é o microfone principal (ou se o Fifine Microphone existe),
        # abrimos APENAS o microfone principal imediatamente (~40ms) para nunca atrasar o início da gravação
        # nem misturar buffers silenciosos de webcam! Se após 350ms ele estiver totalmente mudo, abre os secundários.
        secondary_ids: List[int] = []
        if not streams and num_devs > 0:
            ordered_ids = list(range(num_devs))
            ordered_ids.sort(
                key=lambda d: (
                    0 if d == self._preferred_auto_dev_id else (1 if "fifine microphone" in dev_names.get(d, "").lower() else 2)
                )
            )
            primary_id = ordered_ids[0]
            st = _SingleDeviceStream(primary_id, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, dev_names.get(primary_id, ""))
            if st.opened:
                streams.append(st)
                secondary_ids = ordered_ids[1:]
            else:
                for d_id in ordered_ids[1:]:
                    st2 = _SingleDeviceStream(d_id, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, dev_names.get(d_id, ""))
                    if st2.opened:
                        streams.append(st2)

        if not streams and winmm:
            st = _SingleDeviceStream(WAVE_MAPPER, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, "Mapper")
            if st.opened:
                streams.append(st)

        if not streams:
            self.is_recording = False
            return

        opened_secondaries = False
        noise_floor = 0.00026
        has_spoken = False
        speech_frames = 0
        last_voice_time = time.perf_counter()
        triggered_auto_stop = False

        try:
            while self.is_recording:
                now = time.perf_counter()
                elapsed_total = now - self._start_time

                # Se após 0.45s o microfone primário estiver 100% mudo (max_rms < 0.0001) e houver outros mics, abre fallback
                if not opened_secondaries and secondary_ids and elapsed_total > 0.45:
                    if streams[0].max_rms < 0.00008:
                        opened_secondaries = True
                        for d_id in secondary_ids:
                            st_sec = _SingleDeviceStream(d_id, sample_rate, chunk_bytes, self.NUM_BUFFERS, channels, dev_names.get(d_id, ""))
                            if st_sec.opened:
                                streams.append(st_sec)
                    else:
                        opened_secondaries = True

                # Coleta novos chunks de cada stream aberto
                polled_slices: List[Tuple[_SingleDeviceStream, bytes]] = []
                for st in streams:
                    sl = st.poll()
                    if sl is not None:
                        polled_slices.append((st, sl))

                if polled_slices:
                    # Identifica o stream líder (o que realmente está captando voz com maior EMA RMS)
                    leader_stream = max(streams, key=lambda s: s.ema_rms * (1.2 if "fifine microphone" in s.dev_name.lower() else 1.0))

                    # Atualiza os níveis visuais APENAS quando o stream líder entrega um chunk
                    # (isso garante que um microfone secundário mudo NUNCA zere as barras no meio da fala!)
                    leader_slice = next((sl for st, sl in polled_slices if st is leader_stream), None)
                    if leader_slice is None and len(streams) == 1:
                        leader_slice = polled_slices[0][1]

                    if leader_slice is not None:
                        cur_rms = leader_stream.last_rms
                        self._update_levels(leader_slice, cur_rms)

                        if elapsed_total < 0.16 and not has_spoken and cur_rms < 0.0012:
                            noise_floor = max(0.00012, min(0.0012, 0.75 * noise_floor + 0.25 * cur_rms))
                            self._ambient_noise_rms = noise_floor

                        voice_threshold = max(0.0012, noise_floor * 3.2)
                        if cur_rms >= voice_threshold:
                            speech_frames += 1
                            last_voice_time = now
                            self.is_voice_active = True
                            if speech_frames >= 2:
                                has_spoken = True
                        else:
                            if (now - last_voice_time) > 0.10:
                                self.is_voice_active = False
                            if (
                                self.auto_stop_on_silence
                                and has_spoken
                                and not triggered_auto_stop
                                and (now - last_voice_time) >= 1.50
                                and elapsed_total >= 1.7
                            ):
                                triggered_auto_stop = True
                                if self.on_auto_silence_stop:
                                    threading.Thread(target=self.on_auto_silence_stop, daemon=True).start()
                                    break
                else:
                    time.sleep(0.006)
        finally:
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

    def _update_levels(self, raw_slice: bytes, rms: float) -> None:
        try:
            arr = np.frombuffer(raw_slice, dtype=np.int16).astype(np.float32) / 32768.0
            if arr.size == 0:
                return
            arr = arr - float(np.mean(arr))

            # Piso real medido do Fifine Microphone em silêncio: ~0.00006 a 0.00025.
            # Fala real: ~0.0025 a 0.0450.
            # Gate em 0.0011 garante ZERO movimento em silêncio e resposta imediata ao falar,
            # com teto elástico (headroom 1.4x) para NUNCA saturar/travar as barras em 1.0!
            noise_gate = max(0.0011, min(0.0025, self._ambient_noise_rms * 3.2))
            if rms > noise_gate:
                # Mantém o pico de referência 35% acima do RMS médio para as barras sempre oscilarem sem bater no teto
                self._rolling_peak_rms = max(rms * 1.35, self._rolling_peak_rms * 0.96 + (rms * 1.35) * 0.04)
                self._rolling_peak_rms = max(0.0080, min(0.22, self._rolling_peak_rms))
                denom = max(0.0040, self._rolling_peak_rms - noise_gate)
                rel_rms = min(0.96, max(0.0, (rms - noise_gate) / denom))
                norm_level = min(0.96, max(0.24, pow(rel_rms, 0.58)))
            else:
                self._rolling_peak_rms = max(0.0080, self._rolling_peak_rms * 0.99)
                norm_level = 0.0

            if norm_level > self.current_level:
                self.current_level = 0.80 * norm_level + 0.20 * self.current_level
            else:
                self.current_level = 0.45 * norm_level + 0.55 * self.current_level

            self.peak_level = max(self.current_level, self.peak_level * 0.88)

            if arr.size >= 64:
                if norm_level <= 0.05:
                    # Silêncio: barras recolhem imediatamente para 0.05 (100% paradas no centro)
                    self.waveform_bars = [0.05] * 9
                    return

                # Fala ativa: calcula variação real entre as 9 sub-fatias de tempo + espectro FFT
                time_slices = np.array_split(np.abs(arr), 9)
                slice_peaks = [float(np.mean(s)) if s.size > 0 else 0.0 for s in time_slices]
                max_sp = max(slice_peaks) if slice_peaks else 0.001

                windowed = arr * np.hanning(arr.size)
                fft_mag = np.abs(np.fft.rfft(windowed))
                max_bin = min(len(fft_mag), max(18, int(len(fft_mag) * 0.42)))
                bands = np.array_split(fft_mag[1:max_bin], 9)
                band_vals = [float(np.mean(b)) if b.size > 0 else 0.0 for b in bands]
                max_bv = max(band_vals) if band_vals else 0.001

                envelope_weights = [0.60, 0.78, 0.92, 1.05, 1.15, 1.05, 0.92, 0.78, 0.60]
                new_bars = []
                for i in range(9):
                    t_comp = (slice_peaks[i] / max(0.0002, max_sp * 1.15)) if max_sp > 0 else 0.0
                    f_comp = (band_vals[i] / max(0.0002, max_bv * 1.15)) if max_bv > 0 else 0.0
                    mix = (0.60 * t_comp + 0.40 * f_comp) * norm_level * envelope_weights[i]
                    bar_h = min(0.95, max(0.18, pow(max(0.0, mix), 0.65)))
                    new_bars.append(bar_h)

                self.waveform_bars = [
                    0.75 * nb + 0.25 * ob for nb, ob in zip(new_bars, self.waveform_bars)
                ]
        except Exception:
            pass
