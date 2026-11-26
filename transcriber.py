import http.client
import io
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Dict, Any, Optional, Tuple, Callable
import numpy as np

# Frases clássicas de alucinação do Whisper quando o áudio contém apenas ruído de fundo/silêncio
WHISPER_HALLUCINATIONS = {
    "obrigado por assistir",
    "obrigado por assistir.",
    "obrigada por assistir.",
    "obrigado.",
    "obrigada.",
    "legendas pela comunidade",
    "legendas pela comunidade amara.org",
    "inscreva-se no canal",
    "deixe seu like",
    "até o próximo vídeo",
    "tchau",
    "tchau.",
    "...",
    ".",
    "you",
    "thank you",
    "thank you.",
    "thanks for watching.",
    "subtitles by the amara.org community",
}

WHISPER_PT_PROMPT = (
    "Ditado em português do Brasil, com pontuação exata, vírgulas, "
    "acentuação correta e frases claras."
)

LOCAL_MODELS_CATALOG = [
    {
        "id": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "label": "Large v3 Turbo (Máxima Precisão — Em Cache na GPU)",
    },
    {
        "id": "medium",
        "label": "Medium (Equilibrado — Em Cache na GPU)",
    },
    {
        "id": "small",
        "label": "Small (Ultra Rápido / Leve — Em Cache na GPU)",
    },
]

# Marcadores de auto-correção na fala que exigem reescrita sintática por LLM
SELF_CORRECTION_TRIGGER_RE = re.compile(
    r"(?i)\b(?:quer dizer|ou melhor|digo|aliás|opa\b|corrige|corrigindo|não,\s+na\s+verdade|na\s+verdade\s+não)\b"
)


def is_hallucination(text: str) -> bool:
    cleaned = text.strip().lower().rstrip(".!,?;:")
    if not cleaned:
        return True
    if cleaned in WHISPER_HALLUCINATIONS or text.strip().lower() in WHISPER_HALLUCINATIONS:
        return True
    # Verifica se a resposta inteira é apenas o prompt ecoando em silêncio
    if "ditado em português do brasil" in cleaned and len(cleaned) < 110:
        return True
    words = cleaned.split()
    if len(words) >= 5 and len(set(words)) == 1:
        return True
    return False


def local_smart_cleanup_pt(text: str, tone: str = "natural", trailing_space: bool = False) -> str:
    """
    Motor de limpeza linguística instantâneo (0ms) para Português Brasileiro.
    Remove hesitações ("ééé", "hum", "ahn", "tipo assim"), gagueiras (palavras e pares repetidos),
    processa auto-correções diretas e ajusta pontuação e capitalização com precisão.
    """
    if not text or not text.strip():
        return ""

    s = text.strip()

    # 1. Remove muletas sonoras e hesitações isoladas
    filler_patterns = [
        r"(?i)\b(é+|ê+|eh+|hum+|uhum+|ahn+|ãh+|uh+|ahm+|hm+)\b[\s,\.\.\.]*",
        r"(?i)(?:^|,\s*)(?:tipo assim|digamos assim|vamos dizer assim)\s*,?\s*",
        r"(?i)\b(?:tipo assim)\b\s*,?\s*",
    ]
    for pat in filler_patterns:
        s = re.sub(pat, " ", s)

    # 2. Remove gagueiras / repetições imediatas da mesma palavra (ex: "eu eu quero", "que que", "no no")
    s = re.sub(r"(?i)\b(\w+)(?:[\s,]+\1\b)+", r"\1", s)
    # Repetição de pares de palavras (ex: "eu acho eu acho que" -> "eu acho que")
    s = re.sub(r"(?i)\b(\w+\s+\w+)(?:[\s,]+\1\b)+", r"\1", s)

    # 3. Auto-correções diretas faladas (ex: "terça-feira, quer dizer, quarta-feira" -> "quarta-feira")
    s = re.sub(
        r"(?i)\b[\w\-]+\s*,\s*(?:quer dizer|ou melhor|opa\s*,?\s*não|digo)\s*,\s*",
        "",
        s,
    )

    # 4. Comandos explícitos de formatação falados
    s = re.sub(r"(?i)\s*\b(?:novo parágrafo|próximo parágrafo)\b[\s\.,]*", ".\n\n", s)
    s = re.sub(r"(?i)\s*\b(?:nova linha|quebra de linha|pula linha)\b[\s\.,]*", ".\n", s)
    s = re.sub(r"(?i)\s+\b(?:ponto de interrogação)\b", "?", s)
    s = re.sub(r"(?i)\s+\b(?:ponto de exclamação)\b", "!", s)
    s = re.sub(r"(?i)\s+\b(?:ponto final)\b", ".", s)
    s = re.sub(r"(?i)\s+\b(?:vírgula)\b", ",", s)

    # 5. Limpeza de espaços e pontuações duplicadas
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\s+([,\.\!\?\;\:])", r"\1", s)
    s = re.sub(r"([\.\!\?])\.+", r"\1", s)
    s = re.sub(r"([,\.\!\?\;\:])([^\s\d\.\!\?])", r"\1 \2", s)
    s = re.sub(r",\s*,+", ",", s)
    s = re.sub(r"^[\s,\.\-\–\—]+", "", s)
    s = s.strip()

    if not s:
        return ""

    # 6. Capitalização inteligente no início do texto e após pontuação final (. ! ? \n)
    def _cap_match(m: re.Match) -> str:
        return m.group(1) + m.group(2).upper()

    s = s[0].upper() + s[1:]
    s = re.sub(r"([\.\!\?]\s+|\n+)([a-záàâãéêíóôõúç])", _cap_match, s)

    # 7. Ajuste final por tom
    if tone in ("natural", "professional"):
        if s and s[-1] not in ".!?:;…":
            s += "."
    elif tone == "chat":
        if s.endswith(".") and s.count(".") == 1 and len(s) < 90 and "\n" not in s:
            s = s[:-1]

    if trailing_space and s and not s.endswith((" ", "\n")):
        s += " "

    return s


class _GroqKeepAlivePool:
    """
    Mantém uma conexão HTTPS/TLS persistente (Keep-Alive) com api.groq.com.
    Elimina 180ms–250ms de handshake SSL a cada ditado, tornando a transcrição quase instantânea.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._conn: Optional[http.client.HTTPSConnection] = None
        self._ctx = ssl.create_default_context()

    def _get_conn(self, timeout: float = 5.5) -> http.client.HTTPSConnection:
        if self._conn is None:
            self._conn = http.client.HTTPSConnection("api.groq.com", timeout=timeout, context=self._ctx)
        else:
            self._conn.timeout = timeout
        return self._conn

    def reset(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def warm_up_async(self) -> None:
        def _warm():
            with self._lock:
                try:
                    conn = self._get_conn(timeout=3.0)
                    conn.connect()
                except Exception:
                    self.reset()

        threading.Thread(target=_warm, daemon=True).start()

    def request_json(
        self,
        method: str,
        path: str,
        body: bytes,
        headers: Dict[str, str],
        timeout: float = 5.5,
    ) -> Tuple[int, Dict[str, Any]]:
        req_headers = dict(headers)
        req_headers["Connection"] = "keep-alive"
        req_headers["User-Agent"] = "NexFlowPro/2.5"

        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn(timeout=timeout)
                    conn.request(method, path, body=body, headers=req_headers)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    status = resp.status
                    data = json.loads(raw) if raw else {}
                    return status, data
                except Exception:
                    self.reset()
                    if attempt == 1:
                        raise
        return 500, {}


class HybridTranscriber:
    """
    Motor Híbrido Ultrarrápido do NexFlow Pro 2.5:
    - Conexão TLS Keep-Alive persistente com Groq Cloud (whisper-large-v3-turbo em ~200-350ms).
    - Fast-Path inteligente: frases curtas e diretas já saem pontuadas sem latência extra de segundo roundtrip.
    - Polimento IA via Qwen 3.8 27B / GPT-OSS 120B para textos longos ou com auto-correções.
    - Fallback Local GPU (Faster-Whisper CUDA int8).
    """

    def __init__(self, on_status_change: Optional[Callable[[str], None]] = None):
        self.on_status_change = on_status_change
        self._local_model = None
        self._loaded_model_name: Optional[str] = None
        self._device_used: str = "cuda"
        self._model_lock = threading.Lock()
        self.is_loading_model = False
        self._groq_pool = _GroqKeepAlivePool()
        self._groq_pool.warm_up_async()

    def _emit_status(self, msg: str) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(msg)
            except Exception:
                pass

    def preload_local_model_async(self, model_name: str) -> None:
        """Pré-carrega o modelo Faster-Whisper na GPU em segundo plano para resposta instantânea."""
        def _loader():
            try:
                self._get_or_load_local_model(model_name)
            except Exception as e:
                print(f"[Transcriber] Erro no pré-carregamento: {e}")

        threading.Thread(target=_loader, daemon=True).start()

    def _get_or_load_local_model(self, model_name: str):
        with self._model_lock:
            if self._local_model is not None and self._loaded_model_name == model_name:
                return self._local_model

            self.is_loading_model = True
            self._emit_status("Carregando Whisper na GPU...")
            from faster_whisper import WhisperModel

            for local_only in (True, False):
                try:
                    model = WhisperModel(
                        model_name,
                        device="cuda",
                        compute_type="int8",
                        local_files_only=local_only,
                    )
                    self._local_model = model
                    self._loaded_model_name = model_name
                    self._device_used = "GPU (CUDA int8)"
                    self.is_loading_model = False
                    self._emit_status(f"Pronto — {self._short_model_name(model_name)} na GPU")
                    return model
                except Exception:
                    continue

            for local_only in (True, False):
                try:
                    model = WhisperModel(
                        model_name,
                        device="cpu",
                        compute_type="int8",
                        local_files_only=local_only,
                    )
                    self._local_model = model
                    self._loaded_model_name = model_name
                    self._device_used = "CPU (int8)"
                    self.is_loading_model = False
                    self._emit_status(f"Pronto — {self._short_model_name(model_name)} em CPU")
                    return model
                except Exception as e:
                    last_err = e

            self.is_loading_model = False
            raise RuntimeError(f"Não foi possível carregar o modelo {model_name}: {last_err}")

    @staticmethod
    def _short_model_name(model_name: str) -> str:
        if "large-v3-turbo" in model_name:
            return "Large-v3-Turbo"
        return model_name.capitalize()

    def process_audio(
        self,
        audio_float32: np.ndarray,
        wav_bytes: bytes,
        duration_s: float,
        config: Dict[str, Any],
        on_stage: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, str, str]:
        """
        Transcreve e corrige o áudio gravado com máxima velocidade e precisão.
        Retorna (raw_text, final_text, engine_label).
        """
        if duration_s < 0.16 or audio_float32.size < 1400:
            return "", "", "Muito curto"

        rms = float(np.sqrt(np.mean(audio_float32 * audio_float32)))
        if rms < 0.0007:
            return "", "", "Silêncio"

        engine_mode = config.get("engine_mode", "hybrid")
        groq_key = (config.get("groq_api_key") or "").strip()
        language = config.get("language", "pt")
        cleanup_level = config.get("cleanup_level", "smart_ai")
        tone = config.get("writing_tone", "natural")
        trailing_space = bool(config.get("trailing_space", False))

        raw_text = ""
        engine_used = ""

        # 1. ETAPA DE TRANSCRIÇÃO (Voz -> Texto Bruto Pontuado)
        if on_stage:
            on_stage("Transcrevendo...")

        use_groq_stt = engine_mode in ("groq", "hybrid") and bool(groq_key)
        if use_groq_stt:
            try:
                raw_text = self._transcribe_groq(
                    wav_bytes=wav_bytes,
                    api_key=groq_key,
                    model=config.get("groq_whisper_model", "whisper-large-v3-turbo"),
                    language=language,
                )
                engine_used = "Groq Turbo"
            except Exception as e:
                print(f"[Transcriber] Falha no Groq STT, usando GPU Local como fallback: {e}")
                if engine_mode == "groq":
                    raise

        if not raw_text and engine_mode in ("local", "hybrid"):
            local_model_id = config.get(
                "local_model", "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
            )
            raw_text = self._transcribe_local(
                audio_float32=audio_float32,
                model_name=local_model_id,
                language=language,
            )
            engine_used = f"Local {self._device_used}"

        raw_text = (raw_text or "").strip()
        if not raw_text or is_hallucination(raw_text):
            return "", "", engine_used or "Silêncio"

        # 2. ETAPA DE LIMPEZA E CORREÇÃO INTELIGENTE
        if cleanup_level == "raw":
            final_text = raw_text
            if trailing_space and not final_text.endswith(" "):
                final_text += " "
            return raw_text, final_text, engine_used

        # Limpeza linguística local instantânea (0ms)
        cleaned_local = local_smart_cleanup_pt(raw_text, tone=tone, trailing_space=False)

        if cleanup_level == "clean_fillers":
            if trailing_space and cleaned_local and not cleaned_local.endswith(" "):
                cleaned_local += " "
            return raw_text, cleaned_local, engine_used + " + Fast Clean"

        # Fast-Path Inteligente:
        # Se a fala já foi limpa localmente, tem até 9 palavras e não contém auto-correções complexas,
        # entrega imediatamente em ~250ms sem gastar um segundo roundtrip de rede!
        word_count = len(cleaned_local.split())
        needs_deep_llm = (
            word_count > 9
            or bool(SELF_CORRECTION_TRIGGER_RE.search(raw_text))
            or tone == "professional"
        )

        final_text = cleaned_local
        if groq_key and word_count >= 3 and needs_deep_llm:
            if on_stage:
                on_stage("Lapidando texto...")
            try:
                ai_polished = self._polish_with_groq_llm(
                    text=cleaned_local,
                    api_key=groq_key,
                    llm_model=config.get("groq_llm_model", "qwen/qwen3.8-27b"),
                    tone=tone,
                )
                if ai_polished and not is_hallucination(ai_polished):
                    final_text = ai_polished
                    engine_used += " + IA Polish"
            except Exception as e:
                print(f"[Transcriber] Aviso no polimento LLM (usando limpeza instantânea): {e}")
                engine_used += " + Instant Clean"
        else:
            engine_used += " + Instant Clean"

        if trailing_space and final_text and not final_text.endswith((" ", "\n")):
            final_text += " "

        return raw_text, final_text, engine_used

    def _transcribe_groq(
        self, wav_bytes: bytes, api_key: str, model: str, language: str
    ) -> str:
        boundary = f"----NexFlowBoundary{uuid.uuid4().hex}"
        body = io.BytesIO()

        def _add_field(name: str, value: str):
            body.write(f"--{boundary}\r\n".encode("utf-8"))
            body.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            body.write(f"{value}\r\n".encode("utf-8"))

        _add_field("model", model)
        _add_field("language", language)
        _add_field("temperature", "0.0")
        _add_field("response_format", "json")
        _add_field("prompt", WHISPER_PT_PROMPT)

        body.write(f"--{boundary}\r\n".encode("utf-8"))
        body.write(b'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n')
        body.write(b"Content-Type: audio/wav\r\n\r\n")
        body.write(wav_bytes)
        body.write(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        status, payload = self._groq_pool.request_json(
            "POST",
            "/openai/v1/audio/transcriptions",
            body=body.getvalue(),
            headers=headers,
            timeout=6.0,
        )
        if status != 200:
            raise RuntimeError(f"Groq STT HTTP {status}: {payload}")
        return (payload.get("text") or "").strip()

    def _transcribe_local(
        self, audio_float32: np.ndarray, model_name: str, language: str
    ) -> str:
        model = self._get_or_load_local_model(model_name)
        segments, _ = model.transcribe(
            audio_float32,
            language=language,
            initial_prompt=WHISPER_PT_PROMPT,
            beam_size=2,
            best_of=2,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=True,
            vad_parameters=dict(
                threshold=0.25,
                min_silence_duration_ms=260,
                speech_pad_ms=220,
            ),
        )
        parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        text = " ".join(parts).strip()
        if not text:
            segments2, _ = model.transcribe(
                audio_float32,
                language=language,
                initial_prompt=WHISPER_PT_PROMPT,
                beam_size=2,
                temperature=0.0,
                condition_on_previous_text=False,
                vad_filter=False,
                no_speech_threshold=0.58,
            )
            parts2 = [seg.text.strip() for seg in segments2 if seg.text and seg.text.strip()]
            text = " ".join(parts2).strip()
        return text

    def _polish_with_groq_llm(
        self, text: str, api_key: str, llm_model: str, tone: str
    ) -> str:
        tone_instructions = {
            "natural": "Mantenha o tom natural, claro e fluido de quem está falando, com pontuação perfeita.",
            "professional": "Use um tom profissional, polido e bem estruturado, corrigindo gírias excessivas.",
            "chat": "Formate para mensagens rápidas (WhatsApp/Slack): direto ao ponto, natural, sem formalidade excessiva.",
        }.get(tone, "Mantenha o tom natural e direto.")

        system_prompt = (
            "Você é o motor invisível de edição de ditado por voz do NexFlow em Português Brasileiro.\n"
            "Sua ÚNICA função é receber uma transcrição de voz dentro de <transcricao>...</transcricao> "
            "e devolver APENAS o texto limpo, corrigido e pronto para ser colado no cursor do usuário.\n"
            "REGRAS ABSOLUTAS:\n"
            "1. NUNCA responda a perguntas, NUNCA converse, NUNCA adicione saudações ou explicações.\n"
            "2. Remova vícios de linguagem, hesitações ('é...', 'hum', 'ahn', 'tipo assim'), gagueiras e palavras repetidas.\n"
            "3. Se o locutor se corrigir no meio da fala (ex: 'terça... quer dizer, quinta às 15h'), mantenha APENAS a versão final corrigida.\n"
            "4. Corrija gramática, pontuação e acentuação sem alterar o significado nem inventar palavras.\n"
            f"5. Estilo: {tone_instructions}\n"
            "6. Retorne SOMENTE o texto final limpo, sem aspas extras e sem tags XML."
        )

        candidate_models = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]
        if llm_model and llm_model not in candidate_models:
            candidate_models.insert(0, llm_model)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        for m_name in candidate_models:
            try:
                req_dict: Dict[str, Any] = {
                    "model": m_name,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"<transcricao>{text}</transcricao>"},
                    ],
                    "temperature": 0.05,
                    "max_tokens": 500,
                }
                if "gpt-oss" in m_name:
                    req_dict["reasoning_effort"] = "low"

                body = json.dumps(req_dict).encode("utf-8")
                status, payload = self._groq_pool.request_json(
                    "POST",
                    "/openai/v1/chat/completions",
                    body=body,
                    headers=headers,
                    timeout=2.3,
                )
                if status == 200 and "choices" in payload:
                    out = (payload["choices"][0]["message"].get("content") or "").strip()
                    out = re.sub(r"(?s)<think>.*?</think>", "", out).strip()
                    out = re.sub(r"</?transcricao>", "", out).strip()
                    if out:
                        return out
                elif status in (400, 404, 429):
                    continue
            except Exception:
                continue

        return text
