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
from typing import Dict, Any, Optional, Tuple, Callable, List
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
    "Transcrição literal completa, palavra por palavra, em português do Brasil, "
    "com pontuação correta, vírgulas e acentuação perfeita, sem omitir nenhuma palavra."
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

# Detecta comando de voz "modo prompt" no início da fala (ex: "Modo prompt, crie um site...")
VOICE_PROMPT_TRIGGER_RE = re.compile(
    r"(?is)^\s*(?:ativar\s+|entrar\s+no\s+|em\s+)?(?:modo\s+prompt|criar\s+prompt|gerar\s+prompt|fazer\s+prompt)[\s,:\.\-\–\—]+(.+)$"
)

# Modelos gratuitos inteligentes no OpenRouter (Chineses e Globais de ponta) para rotação
OPENROUTER_FREE_MODELS = [
    "deepseek/deepseek-chat-v3-0324:free",
    "qwen/qwen3-235b-a22b:free",
    "google/gemini-2.0-flash-exp:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "qwen/qwen-2.5-72b-instruct:free",
    "openrouter/free",
]


def is_hallucination(text: str) -> bool:
    cleaned = text.strip().lower().rstrip(".!,?;:")
    if not cleaned:
        return True
    if cleaned in WHISPER_HALLUCINATIONS or text.strip().lower() in WHISPER_HALLUCINATIONS:
        return True
    if "transcrição literal completa" in cleaned and len(cleaned) < 120:
        return True
    words = cleaned.split()
    if len(words) >= 5 and len(set(words)) == 1:
        return True
    return False


def detect_voice_prompt_command(raw_text: str) -> Tuple[bool, str]:
    """
    Verifica se o usuário acionou o Modo Prompt por comando de voz (ex: 'Modo prompt: quero um...').
    Retorna (triggered_by_voice, core_idea_text).
    """
    if not raw_text:
        return False, ""
    m = VOICE_PROMPT_TRIGGER_RE.match(raw_text.strip())
    if m:
        extracted = m.group(1).strip()
        if extracted:
            return True, extracted
    return False, raw_text


def local_smart_cleanup_pt(text: str, tone: str = "natural", trailing_space: bool = False) -> str:
    """
    Limpeza linguística local fiel (0ms):
    Remove apenas muletas sonoras puras ('ééé', 'hum', 'ahn') e gagueiras idênticas ('eu eu'),
    NUNCA comendo palavras reais do usuário.
    """
    if not text or not text.strip():
        return ""

    s = text.strip()

    # 1. Remove apenas hesitações sonoras puras isoladas (não remove palavras reais!)
    filler_patterns = [
        r"(?i)\b(é{2,}|ê{2,}|eh+|hum+|uhum+|ahn+|ãh+|uh+|ahm+|hm+)\b[\s,\.]*",
    ]
    for pat in filler_patterns:
        s = re.sub(pat, " ", s)

    # 2. Remove apenas gagueira idêntica imediata (ex: "eu eu quero" -> "eu quero")
    s = re.sub(r"(?i)\b(\w+)(\s+\1\b)+", r"\1", s)

    # 3. Comandos explícitos de formatação falados
    s = re.sub(r"(?i)\s*\b(?:novo parágrafo|próximo parágrafo)\b[\s\.,]*", ".\n\n", s)
    s = re.sub(r"(?i)\s*\b(?:nova linha|quebra de linha|pula linha)\b[\s\.,]*", ".\n", s)

    # 4. Limpeza de espaços e pontuações duplicadas
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\s+([,\.\!\?\;\:])", r"\1", s)
    s = re.sub(r"([\.\!\?])\.+", r"\1", s)
    s = re.sub(r"([,\.\!\?\;\:])([^\s\d\.\!\?])", r"\1 \2", s)
    s = re.sub(r",\s*,+", ",", s)
    s = re.sub(r"^[\s,\.\-\–\—]+", "", s)
    s = s.strip()

    if not s:
        return ""

    def _cap_match(m: re.Match) -> str:
        return m.group(1) + m.group(2).upper()

    s = s[0].upper() + s[1:]
    s = re.sub(r"([\.\!\?]\s+|\n+)([a-záàâãéêíóôõúç])", _cap_match, s)

    if tone in ("natural", "professional"):
        if s and s[-1] not in ".!?:;…":
            s += "."
    elif tone == "chat":
        if s.endswith(".") and s.count(".") == 1 and len(s) < 90 and "\n" not in s:
            s = s[:-1]

    if trailing_space and s and not s.endswith((" ", "\n")):
        s += " "

    return s


class _KeepAliveHTTPSPool:
    """Gerencia conexões HTTPS Keep-Alive por host para latência mínima."""

    def __init__(self):
        self._lock = threading.Lock()
        self._conns: Dict[str, http.client.HTTPSConnection] = {}
        self._ctx = ssl.create_default_context()

    def _get_conn(self, host: str, timeout: float = 6.0) -> http.client.HTTPSConnection:
        conn = self._conns.get(host)
        if conn is None:
            conn = http.client.HTTPSConnection(host, timeout=timeout, context=self._ctx)
            self._conns[host] = conn
        else:
            conn.timeout = timeout
        return conn

    def reset_host(self, host: str) -> None:
        conn = self._conns.pop(host, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def warm_up_async(self, host: str = "api.groq.com") -> None:
        def _warm():
            with self._lock:
                try:
                    c = self._get_conn(host, timeout=3.0)
                    c.connect()
                except Exception:
                    self.reset_host(host)

        threading.Thread(target=_warm, daemon=True).start()

    def request_json(
        self,
        host: str,
        method: str,
        path: str,
        body: bytes,
        headers: Dict[str, str],
        timeout: float = 6.0,
    ) -> Tuple[int, Dict[str, Any]]:
        req_headers = dict(headers)
        req_headers["Connection"] = "keep-alive"
        req_headers["User-Agent"] = "NexFlowPro/2.6"

        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn(host, timeout=timeout)
                    conn.request(method, path, body=body, headers=req_headers)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    status = resp.status
                    data = json.loads(raw) if raw else {}
                    return status, data
                except Exception:
                    self.reset_host(host)
                    if attempt == 1:
                        raise
        return 500, {}


class HybridTranscriber:
    """
    Motor Híbrido & Roteador Multi-IA Inteligente do NexFlow Pro:
    - Transcrição (STT): Groq Whisper Large v3 Turbo -> OpenAI Whisper -> Local Faster-Whisper GPU.
    - Roteamento Inteligente de LLMs (Intercalação / Round-Robin):
      1º Nível (Gratuitos Inteligentes — Intercalados para velocidade e custo zero):
         • OpenRouter `:free` (DeepSeek V3 Free, Qwen 3 235B Free, Gemini 2.0 Flash Free, Llama 3.3 70B Free)
         • Groq Cloud Free (Qwen 3.8 27B, GPT-OSS 120B)
      2º Nível (Modelos Robustos Diretos — Acionados automaticamente quando necessário ou em fallback):
         • DeepSeek API (`deepseek-chat` V3)
         • Google Gemini API (`gemini-2.5-flash`)
         • OpenAI / ChatGPT API (`gpt-4o-mini`)
    - Suporta Modo Ditado Fiel (sem comer palavras) e Modo Prompt (estruturação de prompts de alta engenharia).
    """

    def __init__(self, on_status_change: Optional[Callable[[str], None]] = None):
        self.on_status_change = on_status_change
        self._local_model = None
        self._loaded_model_name: Optional[str] = None
        self._device_used: str = "cuda"
        self._model_lock = threading.Lock()
        self.is_loading_model = False
        self._http_pool = _KeepAliveHTTPSPool()
        self._http_pool.warm_up_async("api.groq.com")
        self._free_rotation_idx = 0
        self._cooldown_until: Dict[str, float] = {}

    def _emit_status(self, msg: str) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(msg)
            except Exception:
                pass

    def preload_local_model_async(self, model_name: str) -> None:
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
        Transcreve o áudio com 100% de fidelidade (sem comer palavras) e aplica:
        - Modo Ditado Inteligente (correção gramatical fiel), OU
        - Modo Prompt (se o modo ativo for 'prompt_mode' OU se o usuário falou 'Modo prompt...').
        """
        if duration_s < 0.15 or audio_float32.size < 1200:
            return "", "", "Muito curto"

        rms = float(np.sqrt(np.mean(audio_float32 * audio_float32)))
        if rms < 0.0005:
            return "", "", "Silêncio"

        engine_mode = config.get("engine_mode", "hybrid")
        groq_key = (config.get("groq_api_key") or "").strip()
        openai_key = (config.get("openai_api_key") or "").strip()
        language = config.get("language", "pt")
        cleanup_level = config.get("cleanup_level", "smart_ai")
        tone = config.get("writing_tone", "natural")
        trailing_space = bool(config.get("trailing_space", False))
        prompt_style = config.get("prompt_style", "general")

        raw_text = ""
        stt_engine = ""

        # 1. TRANSCRIÇÃO DE ÁUDIO (Voz -> Texto Integral sem cortar palavras)
        if on_stage:
            on_stage("Transcrevendo voz...")

        use_groq_stt = engine_mode in ("groq", "hybrid") and bool(groq_key)
        if use_groq_stt:
            try:
                raw_text = self._transcribe_Multipart_stt(
                    host="api.groq.com",
                    path="/openai/v1/audio/transcriptions",
                    wav_bytes=wav_bytes,
                    api_key=groq_key,
                    model=config.get("groq_whisper_model", "whisper-large-v3-turbo"),
                    language=language,
                )
                stt_engine = "Groq Whisper"
            except Exception as e:
                print(f"[Transcriber] Aviso Groq STT: {e}")

        # Fallback STT para OpenAI Whisper se Groq falhar e usuário tiver chave OpenAI
        if not raw_text and openai_key and engine_mode in ("groq", "hybrid"):
            try:
                raw_text = self._transcribe_Multipart_stt(
                    host="api.openai.com",
                    path="/v1/audio/transcriptions",
                    wav_bytes=wav_bytes,
                    api_key=openai_key,
                    model="whisper-1",
                    language=language,
                )
                stt_engine = "OpenAI Whisper"
            except Exception as e:
                print(f"[Transcriber] Aviso OpenAI STT: {e}")

        # Fallback STT Local GPU Faster-Whisper
        if not raw_text and engine_mode in ("local", "hybrid"):
            local_model_id = config.get(
                "local_model", "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
            )
            raw_text = self._transcribe_local(
                audio_float32=audio_float32,
                model_name=local_model_id,
                language=language,
            )
            stt_engine = f"Local {self._device_used}"

        raw_text = (raw_text or "").strip()
        if not raw_text or is_hallucination(raw_text):
            return "", "", stt_engine or "Silêncio"

        # 2. VERIFICA SE O USUÁRIO ATIVOU O "MODO PROMPT" (POR VOZ OU PELA ABA DA INTERFACE)
        voice_triggered_prompt, extracted_idea = detect_voice_prompt_command(raw_text)
        is_prompt_mode = (cleanup_level == "prompt_mode") or voice_triggered_prompt

        if is_prompt_mode:
            idea_to_structure = extracted_idea if voice_triggered_prompt else raw_text
            if on_stage:
                on_stage("Estruturando Prompt IA...")
            structured_prompt, llm_label = self._generate_structured_prompt_multi_ai(
                idea_text=idea_to_structure,
                config=config,
                prompt_style=prompt_style,
            )
            if trailing_space and structured_prompt and not structured_prompt.endswith((" ", "\n")):
                structured_prompt += " "
            return raw_text, structured_prompt, f"Modo Prompt ({llm_label})"

        # 3. MODO LITERAL (Sem edição)
        if cleanup_level == "raw":
            final_text = raw_text
            if trailing_space and not final_text.endswith(" "):
                final_text += " "
            return raw_text, final_text, stt_engine + " (Literal)"

        # 4. LIMPEZA LOCAL FIEL (0ms, não come nenhuma palavra!)
        cleaned_local = local_smart_cleanup_pt(raw_text, tone=tone, trailing_space=False)

        if cleanup_level == "clean_fillers":
            if trailing_space and cleaned_local and not cleaned_local.endswith(" "):
                cleaned_local += " "
            return raw_text, cleaned_local, stt_engine + " + Rápido"

        # 5. MODO DITADO INTELIGENTE IA (Roteador Multi-IA com fidelidade integral de palavras)
        final_text = cleaned_local
        word_count = len(cleaned_local.split())
        if word_count >= 3:
            if on_stage:
                on_stage("Revisando pontuação...")
            polished, llm_label = self._polish_dictation_multi_ai(
                text=cleaned_local,
                config=config,
                tone=tone,
            )
            if polished and not is_hallucination(polished):
                final_text = polished
                stt_engine += f" + {llm_label}"
            else:
                stt_engine += " + Clean"
        else:
            stt_engine += " + Instant"

        if trailing_space and final_text and not final_text.endswith((" ", "\n")):
            final_text += " "

        return raw_text, final_text, stt_engine

    def _transcribe_Multipart_stt(
        self, host: str, path: str, wav_bytes: bytes, api_key: str, model: str, language: str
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
        status, payload = self._http_pool.request_json(
            host=host,
            method="POST",
            path=path,
            body=body.getvalue(),
            headers=headers,
            timeout=6.5,
        )
        if status != 200:
            raise RuntimeError(f"STT HTTP {status}: {payload}")
        return (payload.get("text") or "").strip()

    def _transcribe_local(
        self, audio_float32: np.ndarray, model_name: str, language: str
    ) -> str:
        model = self._get_or_load_local_model(model_name)
        # VAD suave com speech_pad_ms=400 para nunca cortar início ou fim de palavras!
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
                threshold=0.18,
                min_silence_duration_ms=450,
                speech_pad_ms=400,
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
                no_speech_threshold=0.55,
            )
            parts2 = [seg.text.strip() for seg in segments2 if seg.text and seg.text.strip()]
            text = " ".join(parts2).strip()
        return text

    # =========================================================================
    # ROTEADOR MULTI-IA INTELIGENTE (OpenRouter Free + Groq -> DeepSeek / Gemini / ChatGPT)
    # =========================================================================
    def _build_provider_candidates(self, config: Dict[str, Any], prefer_robust: bool = False) -> List[Dict[str, Any]]:
        """
        Monta a fila de provedores intercalando:
        1) Modelos Gratuitos Inteligentes (OpenRouter :free + Groq LPU + Gemini Flash Free Tier) em Round-Robin.
        2) Modelos Robustos Pagos/Diretos (DeepSeek V3, Gemini 2.5 Flash, OpenAI GPT-4o-mini) como retaguarda!
        """
        openrouter_key = (config.get("openrouter_api_key") or "").strip()
        groq_key = (config.get("groq_api_key") or "").strip()
        deepseek_key = (config.get("deepseek_api_key") or "").strip()
        gemini_key = (config.get("gemini_api_key") or "").strip()
        openai_key = (config.get("openai_api_key") or "").strip()
        route_pref = config.get("preferred_ai_route", "auto_rotate")
        or_model_pref = config.get("preferred_openrouter_model", "auto")

        now = time.perf_counter()
        free_pool: List[Dict[str, Any]] = []
        robust_pool: List[Dict[str, Any]] = []

        # 1. Pool Gratuito: OpenRouter (:free) + Groq Cloud
        if openrouter_key:
            or_models = list(OPENROUTER_FREE_MODELS)
            if or_model_pref and or_model_pref != "auto" and or_model_pref in or_models:
                or_models.remove(or_model_pref)
                or_models.insert(0, or_model_pref)
            for orm in or_models:
                short_lbl = orm.split("/")[-1].replace(":free", "")
                free_pool.append({
                    "id": f"or:{orm}",
                    "label": f"OpenRouter ({short_lbl})",
                    "host": "openrouter.ai",
                    "path": "/api/v1/chat/completions",
                    "api_key": openrouter_key,
                    "model": orm,
                    "extra_headers": {
                        "HTTP-Referer": "https://github.com/CarlosCHD1/nexflow",
                        "X-Title": "NexFlow Pro",
                    },
                })

        if groq_key:
            free_pool.append({
                "id": "groq:qwen3.8-27b",
                "label": "Groq (Qwen 3.8)",
                "host": "api.groq.com",
                "path": "/openai/v1/chat/completions",
                "api_key": groq_key,
                "model": "qwen/qwen3.8-27b",
            })
            free_pool.append({
                "id": "groq:gpt-oss-120b",
                "label": "Groq (GPT-OSS 120B)",
                "host": "api.groq.com",
                "path": "/openai/v1/chat/completions",
                "api_key": groq_key,
                "model": "openai/gpt-oss-120b",
                "reasoning_low": True,
            })

        # Rotaciona o pool gratuito se estiver em auto_rotate e sem modelo fixo do OpenRouter
        if free_pool and or_model_pref == "auto":
            rot = self._free_rotation_idx % len(free_pool)
            self._free_rotation_idx += 1
            free_pool = free_pool[rot:] + free_pool[:rot]

        # 2. Pool Robusto (DeepSeek Direto, Gemini Direto, OpenAI ChatGPT Direto)
        if deepseek_key:
            robust_pool.append({
                "id": "deepseek:chat",
                "label": "DeepSeek V3",
                "host": "api.deepseek.com",
                "path": "/v1/chat/completions",
                "api_key": deepseek_key,
                "model": "deepseek-chat",
            })

        if gemini_key:
            robust_pool.append({
                "id": "gemini:2.5-flash",
                "label": "Gemini 2.5 Flash",
                "host": "generativelanguage.googleapis.com",
                "path": "/v1beta/openai/chat/completions",
                "api_key": gemini_key,
                "model": "gemini-2.5-flash",
            })

        if openai_key:
            robust_pool.append({
                "id": "openai:gpt-4o-mini",
                "label": "ChatGPT (4o-mini)",
                "host": "api.openai.com",
                "path": "/v1/chat/completions",
                "api_key": openai_key,
                "model": "gpt-4o-mini",
            })

        # Respeita a preferência de modelo escolhida nas Configurações (⚙️)
        if route_pref == "free_only":
            ordered = free_pool
        elif route_pref == "deepseek_first":
            ds = [c for c in robust_pool if c["id"].startswith("deepseek")]
            rest = [c for c in (robust_pool + free_pool) if not c["id"].startswith("deepseek")]
            ordered = ds + rest
        elif route_pref == "gemini_first":
            gm = [c for c in robust_pool if c["id"].startswith("gemini")]
            rest = [c for c in (robust_pool + free_pool) if not c["id"].startswith("gemini")]
            ordered = gm + rest
        elif route_pref == "openai_first":
            oa = [c for c in robust_pool if c["id"].startswith("openai")]
            rest = [c for c in (robust_pool + free_pool) if not c["id"].startswith("openai")]
            ordered = oa + rest
        else:
            ordered = (free_pool + robust_pool) if not prefer_robust else (free_pool[:2] + robust_pool + free_pool[2:])

        active_candidates = [c for c in ordered if self._cooldown_until.get(c["id"], 0.0) <= now]
        return active_candidates if active_candidates else ordered

    def _call_multi_ai_router(
        self,
        system_prompt: str,
        user_content: str,
        config: Dict[str, Any],
        max_tokens: int = 700,
        timeout: float = 3.2,
        prefer_robust: bool = False,
    ) -> Tuple[Optional[str], str]:
        candidates = self._build_provider_candidates(config, prefer_robust=prefer_robust)
        if not candidates:
            return None, "Local"

        for cand in candidates:
            cid = cand["id"]
            try:
                req_dict: Dict[str, Any] = {
                    "model": cand["model"],
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.1,
                    "max_tokens": max_tokens,
                }
                if cand.get("reasoning_low"):
                    req_dict["reasoning_effort"] = "low"

                headers = {
                    "Authorization": f"Bearer {cand['api_key']}",
                    "Content-Type": "application/json",
                }
                if cand.get("extra_headers"):
                    headers.update(cand["extra_headers"])

                status, payload = self._http_pool.request_json(
                    host=cand["host"],
                    method="POST",
                    path=cand["path"],
                    body=json.dumps(req_dict).encode("utf-8"),
                    headers=headers,
                    timeout=timeout,
                )
                if status == 200 and "choices" in payload and payload["choices"]:
                    out = (payload["choices"][0].get("message", {}).get("content") or "").strip()
                    out = re.sub(r"(?s)<think>.*?</think>", "", out).strip()
                    out = re.sub(r"</?(?:transcricao|ideia)>", "", out).strip()
                    if out:
                        return out, cand["label"]
                elif status in (429, 502, 503):
                    # Coloca este modelo específico em cooldown por 45s e passa instantaneamente para o próximo!
                    self._cooldown_until[cid] = time.perf_counter() + 45.0
                    continue
                elif status in (400, 401, 403, 404):
                    self._cooldown_until[cid] = time.perf_counter() + 120.0
                    continue
            except Exception as e:
                print(f"[Router] Aviso em {cand['label']}: {e}")
                self._cooldown_until[cid] = time.perf_counter() + 20.0
                continue

        return None, "Local"

    def _polish_dictation_multi_ai(
        self, text: str, config: Dict[str, Any], tone: str
    ) -> Tuple[str, str]:
        tone_instructions = {
            "natural": "Mantenha o tom natural, claro e fluido de quem está falando, com pontuação perfeita.",
            "professional": "Use um tom profissional, polido e bem estruturado.",
            "chat": "Formate para mensagens rápidas (WhatsApp/Slack): direto e natural.",
        }.get(tone, "Mantenha o tom natural e direto.")

        system_prompt = (
            "Você é o revisor invisível de ditado por voz do NexFlow em Português Brasileiro.\n"
            "Receba a transcrição dentro de <transcricao>...</transcricao> e devolva APENAS o texto pontuado e corrigido.\n"
            "REGRAS INVIOLÁVEIS:\n"
            "1. PROIBIDO COMER PALAVRAS OU RESUMIR: Você deve preservar 100% das informações, frases e palavras significativas que o usuário falou. NUNCA encurte nem omita trechos.\n"
            "2. NUNCA responda a perguntas nem converse. Apenas pontue e corrija o texto falado.\n"
            "3. Remova apenas gagueiras involuntárias óbvias ('é...', 'hum') e corrija erros gramaticais ou de concordância.\n"
            "4. Se o locutor fizer uma correção explícita na fala ('na terça, quer dizer, na quinta'), aplique a correção mantendo o restante intacto.\n"
            f"5. Estilo: {tone_instructions}\n"
            "6. Retorne SOMENTE o texto final limpo, sem comentários e sem tags."
        )

        out, label = self._call_multi_ai_router(
            system_prompt=system_prompt,
            user_content=f"<transcricao>{text}</transcricao>",
            config=config,
            max_tokens=800,
            timeout=2.6,
            prefer_robust=False,
        )
        if out:
            # Trava de segurança anti-corte: se o modelo comeu mais de 35% das palavras num texto longo, mantém o original limpo!
            orig_words = len(text.split())
            out_words = len(out.split())
            if orig_words >= 8 and out_words < int(orig_words * 0.62):
                return text, "Fiel Local"
            return out, label
        return text, "Fiel Local"

    def _generate_structured_prompt_multi_ai(
        self, idea_text: str, config: Dict[str, Any], prompt_style: str = "general"
    ) -> Tuple[str, str]:
        """
        Converte a ideia falada pelo usuário em um Prompt Estruturado de alta engenharia.
        """
        style_guide = {
            "general": (
                "Estruture como um Prompt Mestre claro, direto e altamente eficaz contendo: "
                "Objetivo Principal, Contexto/Papel do Especialista, Requisitos Detalhados (em tópicos) e Formato de Entrega esperado."
            ),
            "code": (
                "Estruture como um Prompt de Engenharia de Software/UI contendo: "
                "Objetivo Técnico, Arquitetura/Tecnologias, Requisitos Funcionais e Visuais (UI/UX), Regras de Qualidade e Critérios de Aceite."
            ),
            "creative": (
                "Estruture como um Briefing/Prompt Criativo e Visual detalhado (Direção de Arte, Paleta, Atmosfera, Roteiro/Composição e Detalhes Técnicos)."
            ),
        }.get(prompt_style, "Estruture como um Prompt Mestre claro, completo e acionável.")

        system_prompt = (
            "Você é um Engenheiro de Prompts Sênior do NexFlow.\n"
            "O usuário vai ditar uma ideia, pedido ou rascunho falado dentro de <ideia>...</ideia>.\n"
            "Sua missão é transformar essa ideia falada em um PROMPT ESTRUTURADO, PROFISSIONAL, COMPLETO E PRONTO PARA USO "
            "(para ser enviado a uma IA como Claude, ChatGPT, Antigravity ou Cursor).\n"
            "REGRAS:\n"
            "1. NÃO execute a tarefa; ESCREVA O PROMPT que instrui a IA a executar a tarefa com excelência.\n"
            "2. Capture 100% das intenções, restrições e detalhes mencionados pelo usuário na fala, sem omitir nada.\n"
            f"3. {style_guide}\n"
            "4. Escreva em Português Brasileiro claro, persuasivo e bem formatado.\n"
            "5. Retorne APENAS o prompt estruturado final, pronto para uso, sem introduções como 'Aqui está o seu prompt:'."
        )

        out, label = self._call_multi_ai_router(
            system_prompt=system_prompt,
            user_content=f"<ideia>{idea_text}</ideia>",
            config=config,
            max_tokens=1100,
            timeout=5.0,
            prefer_robust=True,
        )
        if out:
            return out, label

        # Fallback offline caso esteja sem internet
        cleaned_idea = local_smart_cleanup_pt(idea_text, tone="professional")
        fallback_prompt = (
            f"Atue como um especialista sênior e execute a seguinte solicitação com máxima qualidade e atenção aos detalhes:\n\n"
            f"### Objetivo & Contexto\n{cleaned_idea}\n\n"
            f"### Requisitos de Execução\n"
            f"- Siga fielmente todas as especificações acima.\n"
            f"- Entregue uma solução completa, clara, estruturada e pronta para aplicação prática."
        )
        return fallback_prompt, "Local Template"
