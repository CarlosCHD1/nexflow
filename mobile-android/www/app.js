/**
 * NexFlow Mobile & Tablet (Android / Google Play Store)
 * - 5 Etapas Visuais na Pílula com barras 100% atreladas à fala real (Web Audio API AnalyserNode)
 * - Ditado Fiel sem comer palavras + Modo Prompt (por comando de voz "Modo prompt..." ou botão)
 * - Roteador Multi-IA (OpenRouter :free + Groq Cloud -> DeepSeek V3 / Gemini 2.5 / ChatGPT)
 * - Gravador Studio WAV 48kHz real no celular e tablet + Integração NexNote
 */

const STORAGE_KEY = "nexflow_mobile_config_v26";
const NEXNOTE_API_URL = "https://nexnote.nexbrand.com.br";

const OPENROUTER_FREE_MODELS = [
  "deepseek/deepseek-chat-v3-0324:free",
  "qwen/qwen3-235b-a22b:free",
  "google/gemini-2.0-flash-exp:free",
  "meta-llama/llama-3.3-70b-instruct:free",
];

const WHISPER_PT_PROMPT =
  "Transcrição literal completa, palavra por palavra, em português do Brasil, com pontuação correta, vírgulas e acentuação perfeita, sem omitir nenhuma palavra.";

const defaultConfig = {
  cleanup_level: "smart_ai",
  prompt_style: "general",
  preferred_ai_route: "auto_rotate",
  preferred_openrouter_model: "auto",
  groq_api_key: "",
  openrouter_api_key: "",
  deepseek_api_key: "",
  gemini_api_key: "",
  openai_api_key: "",
  nexnote_token: "",
  nexnote_email: "",
};

let config = { ...defaultConfig };
try {
  const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  config = { ...defaultConfig, ...saved };
} catch (_) {}

function saveConfig() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(config));
}

// Estado global de captura de áudio
let isRecording = false;
let isStudioAudioMode = false;
let isNoteMode = false;
let audioCtx = null;
let mediaStream = null;
let analyser = null;
let scriptProcessor = null;
let pcmChunks = [];
let recordStartTime = 0;
let animFrameId = null;
let freeRotationIdx = 0;
let studioRecordings = [];

// Elementos de UI
const voicePill = document.getElementById("voicePill");
const pillTimer = document.getElementById("pillTimer");
const pillBarsContainer = document.getElementById("pillBarsContainer");
const pillBars = Array.from(document.querySelectorAll("#pillBarsContainer .v-bar"));
const pillSpinner = document.getElementById("pillSpinner");
const pillDoneIcon = document.getElementById("pillDoneIcon");
const btnPillCancel = document.getElementById("btnPillCancel");
const statusBadge = document.getElementById("statusBadge");
const stageHeadline = document.getElementById("stageHeadline");
const stageSubtext = document.getElementById("stageSubtext");
const btnMainMic = document.getElementById("btnMainMic");
const btnQuickPrompt = document.getElementById("btnQuickPrompt");
const txtOutput = document.getElementById("txtOutput");
const engineUsedBar = document.getElementById("engineUsedBar");

// =========================================================================
// 1. CONTROLE DAS 5 ETAPAS VISUAIS DA PÍLULA
// =========================================================================
function setPillVisualStage(stage, headlineText = "", subText = "") {
  voicePill.className = "nex-pill";
  pillBarsContainer.classList.remove("hidden");
  pillSpinner.classList.add("hidden");
  pillDoneIcon.classList.add("hidden");
  btnPillCancel.classList.add("hidden");

  if (stage === "idle") {
    voicePill.classList.add("state-idle");
    pillBars.forEach((b) => {
      b.style.width = "7px";
      b.style.backgroundColor = "#5F5A52";
    });
    const isPm = config.cleanup_level === "prompt_mode";
    statusBadge.textContent = isPm ? "🎯 Modo Prompt" : "● Pronto";
    stageHeadline.textContent = headlineText || (isPm ? "Modo Prompt Ativo" : "Toque para falar");
    stageSubtext.textContent =
      subText || "Ditado fiel sem comer palavras ou comece falando 'Modo prompt...'";
    btnMainMic.textContent = "🎙️ Falar Agora";
    btnMainMic.classList.remove("recording-active");
  } else if (stage === "recording_silent") {
    voicePill.classList.add("state-recording-silent");
    btnPillCancel.classList.remove("hidden");
    pillBars.forEach((b) => {
      b.style.width = "7px";
      b.style.backgroundColor = "#5F5A52";
    });
    statusBadge.textContent = "● Ouvindo...";
    stageHeadline.textContent = headlineText || "Microfone Ativo — Pode falar";
    stageSubtext.textContent = subText || "As barras se movem assim que sua voz é captada.";
    btnMainMic.textContent = "⏹ Parar e Transcrever";
    btnMainMic.classList.add("recording-active");
  } else if (stage === "recording_speaking") {
    voicePill.classList.add("state-recording-speaking");
    btnPillCancel.classList.remove("hidden");
    statusBadge.textContent = "● Captando Voz";
    stageHeadline.textContent = headlineText || "Captando sua fala...";
    btnMainMic.textContent = "⏹ Parar e Transcrever";
    btnMainMic.classList.add("recording-active");
  } else if (stage === "processing") {
    voicePill.classList.add("state-processing");
    pillBarsContainer.classList.add("hidden");
    pillSpinner.classList.remove("hidden");
    statusBadge.textContent = "● Processando IA...";
    stageHeadline.textContent = headlineText || "Processando com IA...";
    stageSubtext.textContent = subText || "Estruturando texto com precisão integral.";
    btnMainMic.textContent = "⏳ Processando...";
  } else if (stage === "done") {
    voicePill.classList.add("state-done");
    pillBarsContainer.classList.add("hidden");
    pillDoneIcon.classList.remove("hidden");
    statusBadge.textContent = "✓ Entregue";
    stageHeadline.textContent = headlineText || "✓ Concluído e Copiado!";
    setTimeout(() => {
      if (!isRecording) setPillVisualStage("idle");
    }, 1000);
  }
}

// =========================================================================
// 2. CAPTURA DE ÁUDIO PCM WAV (16kHz Ditado / 48kHz Studio) + BARRAS EM TEMPO REAL
// =========================================================================
async function startAudioCapture({ studioMode = false, noteMode = false } = {}) {
  if (isRecording) {
    await stopAudioCapture(false);
    return;
  }

  try {
    const targetSampleRate = studioMode ? 48000 : 16000;
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: !studioMode,
        noiseSuppression: !studioMode,
        autoGainControl: true,
        sampleRate: targetSampleRate,
      },
    });

    audioCtx = new (window.AudioContext || window.webkitAudioContext)({
      sampleRate: targetSampleRate,
    });
    const source = audioCtx.createMediaStreamSource(mediaStream);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 256;
    analyser.smoothingTimeConstant = 0.55;

    scriptProcessor = audioCtx.createScriptProcessor(2048, 1, 1);
    pcmChunks = [];

    scriptProcessor.onaudioprocess = (e) => {
      if (!isRecording) return;
      const input = e.inputBuffer.getChannelData(0);
      pcmChunks.push(new Float32Array(input));
    };

    source.connect(analyser);
    analyser.connect(scriptProcessor);
    scriptProcessor.connect(audioCtx.destination);

    isRecording = true;
    isStudioAudioMode = studioMode;
    isNoteMode = noteMode;
    recordStartTime = performance.now();

    if (navigator.vibrate) navigator.vibrate(25);

    setPillVisualStage(
      "recording_silent",
      studioMode ? "🔴 Gravando Áudio Studio 48kHz" : noteMode ? "📝 Gravando Nota NexNote" : "Microfone Ativo — Pode falar"
    );

    if (studioMode) {
      const btnStudio = document.getElementById("btnRecordStudioAudio");
      btnStudio.textContent = "⏹ Parar e Salvar WAV";
      btnStudio.classList.add("recording-active");
    }

    runLiveVoiceVisualizer();
  } catch (err) {
    alert("Permissão de microfone necessária para gravar: " + err.message);
  }
}

function runLiveVoiceVisualizer() {
  if (!isRecording || !analyser) return;

  const freqData = new Uint8Array(analyser.frequencyBinCount);
  const timeData = new Float32Array(analyser.fftSize);
  let speakingHoldUntil = 0;

  function frame() {
    if (!isRecording) return;

    const now = performance.now();
    const elapsedSec = Math.floor((now - recordStartTime) / 1000);
    const mins = Math.floor(elapsedSec / 60);
    const secs = elapsedSec % 60;
    pillTimer.textContent = mins === 0 ? `${secs}s` : `${mins}:${secs.toString().padStart(2, "0")}`;

    if (isStudioAudioMode) {
      const stBanner = document.getElementById("audioSaveStatus");
      stBanner.textContent = `🔴 GRAVANDO ÁUDIO 48kHz (${pillTimer.textContent})... Toque em Parar para salvar!`;
    }

    analyser.getFloatTimeDomainData(timeData);
    let sumSq = 0;
    for (let i = 0; i < timeData.length; i++) {
      sumSq += timeData[i] * timeData[i];
    }
    const rms = Math.sqrt(sumSq / timeData.length);

    // Gate calibrado: silêncio fica parado (7px); fala real (> 0.012) movimenta as 9 barras!
    if (rms > 0.012) {
      speakingHoldUntil = now + 150;
    }
    const isSpeakingNow = now < speakingHoldUntil;

    if (isSpeakingNow) {
      if (!voicePill.classList.contains("state-recording-speaking")) {
        voicePill.classList.remove("state-recording-silent");
        voicePill.classList.add("state-recording-speaking");
      }
      analyser.getByteFrequencyData(freqData);
      const phase = now * 0.012;
      const normVoice = Math.min(1.0, Math.pow(rms * 14, 0.55));

      for (let i = 0; i < 9; i++) {
        const binVal = freqData[2 + i * 3] / 255.0;
        const osc = 0.35 + 0.65 * (0.5 + 0.5 * Math.sin(phase * (1.2 + (i % 3) * 0.35) + i * 1.3));
        const lvl = Math.min(1.0, Math.max(0.22, (0.5 * binVal + 0.5 * normVoice) * osc));
        const widthPx = Math.round(8 + lvl * 34); // Expande até 42px
        pillBars[i].style.width = `${widthPx}px`;
        pillBars[i].style.backgroundColor = lvl > 0.62 ? "#F5F0E6" : "#FF5A1F";
      }
    } else {
      if (!voicePill.classList.contains("state-recording-silent")) {
        voicePill.classList.remove("state-recording-speaking");
        voicePill.classList.add("state-recording-silent");
      }
      for (let i = 0; i < 9; i++) {
        pillBars[i].style.width = "7px";
        pillBars[i].style.backgroundColor = "#5F5A52";
      }
    }

    animFrameId = requestAnimationFrame(frame);
  }

  animFrameId = requestAnimationFrame(frame);
}

function encodeWavFromFloat32(chunks, sampleRate) {
  let totalLen = 0;
  for (const c of chunks) totalLen += c.length;
  const merged = new Float32Array(totalLen);
  let offset = 0;
  for (const c of chunks) {
    merged.set(c, offset);
    offset += c.length;
  }

  // Normalização suave para ditado
  let peak = 0;
  for (let i = 0; i < merged.length; i++) {
    const a = Math.abs(merged[i]);
    if (a > peak) peak = a;
  }
  const gain = peak > 0.001 && peak < 0.75 ? Math.min(12.0, 0.85 / peak) : 1.0;

  const buffer = new ArrayBuffer(44 + merged.length * 2);
  const view = new DataView(buffer);
  const writeStr = (pos, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + merged.length * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, merged.length * 2, true);

  let idx = 44;
  for (let i = 0; i < merged.length; i++) {
    const s = Math.max(-1, Math.min(1, merged[i] * gain));
    view.setInt16(idx, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    idx += 2;
  }

  return {
    wavBlob: new Blob([buffer], { type: "audio/wav" }),
    durationSec: merged.length / sampleRate,
  };
}

async function stopAudioCapture(cancelled = false) {
  if (!isRecording) return;
  isRecording = false;
  if (animFrameId) cancelAnimationFrame(animFrameId);

  const sampleRate = audioCtx ? audioCtx.sampleRate : 16000;
  try {
    if (scriptProcessor) scriptProcessor.disconnect();
    if (analyser) analyser.disconnect();
    if (mediaStream) mediaStream.getTracks().forEach((t) => t.stop());
    if (audioCtx) await audioCtx.close();
  } catch (_) {}

  const wasStudio = isStudioAudioMode;
  const wasNote = isNoteMode;
  isStudioAudioMode = false;
  isNoteMode = false;

  if (wasStudio) {
    const btnStudio = document.getElementById("btnRecordStudioAudio");
    btnStudio.textContent = "⏺ Gravar Áudio Studio";
    btnStudio.classList.remove("recording-active");
  }

  if (cancelled || pcmChunks.length === 0) {
    setPillVisualStage("idle");
    return;
  }

  const { wavBlob, durationSec } = encodeWavFromFloat32(pcmChunks, sampleRate);
  pcmChunks = [];

  if (durationSec < 0.25) {
    setPillVisualStage("idle", "Fala muito curta");
    return;
  }

  if (wasStudio) {
    saveStudioWavRecording(wavBlob, durationSec);
    return;
  }

  await processDictationOrPrompt(wavBlob, durationSec, wasNote);
}

// =========================================================================
// 3. GRAVADOR STUDIO WAV 48kHz NO CELULAR & TABLET
// =========================================================================
function saveStudioWavRecording(wavBlob, durationSec) {
  const now = new Date();
  const stamp = now.toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const filename = `Gravacao_${stamp}.wav`;
  const url = URL.createObjectURL(wavBlob);

  studioRecordings.unshift({
    filename,
    url,
    blob: wavBlob,
    durationSec: durationSec.toFixed(1),
    sizeKb: (wavBlob.size / 1024).toFixed(1),
    time: now.toLocaleTimeString(),
  });

  const stBanner = document.getElementById("audioSaveStatus");
  stBanner.textContent = `✓ Áudio salvo: ${filename} (${durationSec.toFixed(1)}s)`;

  renderStudioAudiosList();
  setPillVisualStage("done", "✓ Áudio WAV Salvo!");
}

function renderStudioAudiosList() {
  const container = document.getElementById("studioAudiosList");
  if (studioRecordings.length === 0) {
    container.innerHTML = `<div class="empty-list-msg">Nenhum áudio gravado ainda.</div>`;
    return;
  }
  container.innerHTML = "";
  studioRecordings.forEach((rec) => {
    const item = document.createElement("div");
    item.className = "audio-item";
    item.innerHTML = `
      <div class="audio-item-top">
        <span>🎙️ ${rec.filename} (${rec.durationSec}s)</span>
        <a href="${rec.url}" download="${rec.filename}" class="chip-btn accent" style="text-decoration:none;">⬇ Baixar WAV</a>
      </div>
      <audio controls src="${rec.url}"></audio>
    `;
    container.appendChild(item);
  });
}

// =========================================================================
// 4. TRANSCRIÇÃO WHISPER + ROTEADOR MULTI-IA + MODO PROMPT
// =========================================================================
function localSmartCleanupPt(text) {
  if (!text) return "";
  let s = text.trim();
  s = s.replace(/\b(é{2,}|ê{2,}|eh+|hum+|uhum+|ahn+|ãh+)\b[\s,.]*/gi, " ");
  s = s.replace(/\b(\w+)(\s+\1\b)+/gi, "$1");
  s = s.replace(/\s+/g, " ").trim();
  if (!s) return "";
  s = s.charAt(0).toUpperCase() + s.slice(1);
  if (!/[.!?:;…]$/.test(s)) s += ".";
  return s;
}

function detectVoicePromptCommand(rawText) {
  const m = rawText
    .trim()
    .match(/^(?:ativar\s+|entrar\s+no\s+|em\s+)?(?:modo\s+prompt|criar\s+prompt|gerar\s+prompt|fazer\s+prompt)[\s,:.\-–—]+(.+)$/is);
  if (m && m[1]) return { triggered: true, idea: m[1].trim() };
  return { triggered: false, idea: rawText };
}

async function transcribeWithWhisperApi(wavBlob) {
  const groqKey = (config.groq_api_key || "").trim();
  const openaiKey = (config.openai_api_key || "").trim();

  if (!groqKey && !openaiKey) {
    throw new Error("Configure sua chave Groq Cloud ou OpenAI na aba ⚙️ Config para transcrever no celular/tablet.");
  }

  const form = new FormData();
  form.append("file", wavBlob, "speech.wav");
  form.append("language", "pt");
  form.append("temperature", "0.0");
  form.append("response_format", "json");
  form.append("prompt", WHISPER_PT_PROMPT);

  if (groqKey) {
    form.append("model", "whisper-large-v3-turbo");
    const resp = await fetch("https://api.groq.com/openai/v1/audio/transcriptions", {
      method: "POST",
      headers: { Authorization: `Bearer ${groqKey}` },
      body: form,
    });
    if (resp.ok) {
      const data = await resp.json();
      return { text: (data.text || "").trim(), sttLabel: "Groq Whisper" };
    }
  }

  if (openaiKey) {
    form.set("model", "whisper-1");
    const resp = await fetch("https://api.openai.com/v1/audio/transcriptions", {
      method: "POST",
      headers: { Authorization: `Bearer ${openaiKey}` },
      body: form,
    });
    if (resp.ok) {
      const data = await resp.json();
      return { text: (data.text || "").trim(), sttLabel: "OpenAI Whisper" };
    }
  }

  throw new Error("Falha ao comunicar com a API de transcrição. Verifique sua chave em ⚙️ Config.");
}

async function callMultiAiRouter(systemPrompt, userContent) {
  const candidates = [];
  const orKey = (config.openrouter_api_key || "").trim();
  const groqKey = (config.groq_api_key || "").trim();
  const dsKey = (config.deepseek_api_key || "").trim();
  const gemKey = (config.gemini_api_key || "").trim();
  const oaKey = (config.openai_api_key || "").trim();

  const freePool = [];
  if (orKey) {
    let models = [...OPENROUTER_FREE_MODELS];
    if (config.preferred_openrouter_model !== "auto") {
      models = [config.preferred_openrouter_model, ...models.filter((m) => m !== config.preferred_openrouter_model)];
    }
    models.forEach((m) => {
      freePool.push({
        label: `OpenRouter (${m.split("/").pop().replace(":free", "")})`,
        url: "https://openrouter.ai/api/v1/chat/completions",
        key: orKey,
        model: m,
      });
    });
  }
  if (groqKey) {
    freePool.push({
      label: "Groq (Qwen 3.8)",
      url: "https://api.groq.com/openai/v1/chat/completions",
      key: groqKey,
      model: "qwen/qwen3.8-27b",
    });
  }

  if (freePool.length > 0 && config.preferred_openrouter_model === "auto") {
    const rot = freeRotationIdx % freePool.length;
    freeRotationIdx++;
    freePool.push(...freePool.splice(0, rot));
  }

  const robustPool = [];
  if (dsKey) {
    robustPool.push({
      label: "DeepSeek V3",
      url: "https://api.deepseek.com/v1/chat/completions",
      key: dsKey,
      model: "deepseek-chat",
    });
  }
  if (gemKey) {
    robustPool.push({
      label: "Gemini 2.5 Flash",
      url: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
      key: gemKey,
      model: "gemini-2.5-flash",
    });
  }
  if (oaKey) {
    robustPool.push({
      label: "ChatGPT (4o-mini)",
      url: "https://api.openai.com/v1/chat/completions",
      key: oaKey,
      model: "gpt-4o-mini",
    });
  }

  if (config.preferred_ai_route === "free_only") {
    candidates.push(...freePool);
  } else if (config.preferred_ai_route === "deepseek_first") {
    candidates.push(...robustPool.filter((c) => c.label.includes("DeepSeek")), ...freePool, ...robustPool);
  } else if (config.preferred_ai_route === "gemini_first") {
    candidates.push(...robustPool.filter((c) => c.label.includes("Gemini")), ...freePool, ...robustPool);
  } else if (config.preferred_ai_route === "openai_first") {
    candidates.push(...robustPool.filter((c) => c.label.includes("ChatGPT")), ...freePool, ...robustPool);
  } else {
    candidates.push(...freePool, ...robustPool);
  }

  for (const cand of candidates) {
    try {
      const resp = await fetch(cand.url, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${cand.key}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          model: cand.model,
          messages: [
            { role: "system", content: systemPrompt },
            { role: "user", content: userContent },
          ],
          temperature: 0.1,
          max_tokens: 900,
        }),
      });
      if (resp.ok) {
        const data = await resp.json();
        let out = (data.choices?.[0]?.message?.content || "").trim();
        out = out.replace(/<think>[\s\S]*?<\/think>/g, "").trim();
        out = out.replace(/<\/?(?:transcricao|ideia)>/g, "").trim();
        if (out) return { text: out, label: cand.label };
      }
    } catch (_) {}
  }
  return { text: null, label: "Local Clean" };
}

async function processDictationOrPrompt(wavBlob, durationSec, saveAsNexNote = false) {
  setPillVisualStage("processing");
  const t0 = performance.now();

  try {
    const { text: rawText, sttLabel } = await transcribeWithWhisperApi(wavBlob);
    if (!rawText) {
      setPillVisualStage("idle", "Nenhuma fala detectada");
      return;
    }

    const { triggered, idea } = detectVoicePromptCommand(rawText);
    const isPromptMode = !saveAsNexNote && (config.cleanup_level === "prompt_mode" || triggered);

    let finalText = rawText;
    let engineLabel = sttLabel;

    if (isPromptMode) {
      const sysPrompt =
        "Você é um Engenheiro de Prompts Sênior do NexFlow. Transforme a ideia falada dentro de <ideia>...</ideia> em um PROMPT ESTRUTURADO, COMPLETO E PRONTO PARA USO (com Objetivo, Papel do Especialista, Requisitos Detalhados e Formato de Entrega). Capture 100% dos detalhes ditos pelo usuário. Retorne APENAS o prompt estruturado.";
      const res = await callMultiAiRouter(sysPrompt, `<ideia>${idea}</ideia>`);
      finalText = res.text || localSmartCleanupPt(idea);
      engineLabel = `Modo Prompt (${res.label})`;
    } else if (config.cleanup_level === "raw") {
      finalText = rawText;
      engineLabel = `${sttLabel} (Literal)`;
    } else if (config.cleanup_level === "clean_fillers") {
      finalText = localSmartCleanupPt(rawText);
      engineLabel = `${sttLabel} + Rápido`;
    } else {
      const cleaned = localSmartCleanupPt(rawText);
      const sysDict =
        "Você é o revisor invisível de ditado por voz do NexFlow em Português Brasileiro. Receba a transcrição em <transcricao>...</transcricao> e devolva APENAS o texto pontuado e corrigido. REGRA INVIOLÁVEL: PROIBIDO COMER PALAVRAS OU RESUMIR. Preserve 100% das palavras significativas do locutor.";
      const res = await callMultiAiRouter(sysDict, `<transcricao>${cleaned}</transcricao>`);
      finalText = res.text || cleaned;
      engineLabel = `${sttLabel} + ${res.label}`;
    }

    txtOutput.value = finalText;
    const elapsed = ((performance.now() - t0) / 1000).toFixed(2);
    engineUsedBar.textContent = `✓ ${elapsed}s • ${engineLabel}`;

    try {
      await navigator.clipboard.writeText(finalText);
    } catch (_) {}

    if (saveAsNexNote) {
      await pushNoteToNexNote(finalText, durationSec);
    } else {
      setPillVisualStage("done", "✓ Transcrito e Copiado!");
    }
  } catch (err) {
    setPillVisualStage("idle", "Aviso na Transcrição", err.message);
    engineUsedBar.textContent = `⚠️ ${err.message}`;
  }
}

// =========================================================================
// 5. INTEGRAÇÃO NEXNOTE (MESMA CONTA DO CELULAR, TABLET E PC)
// =========================================================================
async function pushNoteToNexNote(text, durationSec = 0) {
  if (!config.nexnote_token) {
    alert("Conecte sua conta do NexNote na aba ⚙️ Config primeiro.");
    switchTab("settings");
    setPillVisualStage("idle");
    return;
  }

  const nowIso = new Date().toISOString();
  const title = text.split("\n")[0].split(/[.!?]/)[0].slice(0, 48).trim() || "Nota ditada";
  const note = {
    id: `note-${Date.now()}-nf-mob`,
    sourceType: "text",
    polishStyle: "idea",
    folderId: "folder-ideas",
    pinned: false,
    color: "butter",
    createdAt: nowIso,
    updatedAt: nowIso,
    audioDurationSeconds: Number(durationSec.toFixed(1)),
    aiProvider: "manual",
    wordCount: text.split(/\s+/).length,
    fullTranscriptText: text,
    transcript: [{ id: "seg-1", speaker: "A", timestamp: "00:00:00", seconds: 0, text }],
    structured: {
      emoji: "",
      title,
      evaluationHeading: "",
      evaluationText: "",
      generalSummary: text,
      sections: [],
      keyPoints: [],
      nextSteps: [],
      risks: [],
      deadlines: [],
      metrics: [],
      synthesisTable: [],
      suggestedTags: ["ditado", "mobile"],
      suggestedDueInDays: null,
    },
    chatHistory: [],
  };

  try {
    const resp = await fetch(`${NEXNOTE_API_URL}/api/sync`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${config.nexnote_token}`,
      },
      body: JSON.stringify({
        cursor: 9007199254740991,
        notes: [note],
        deletedNoteIds: [],
      }),
    });
    if (resp.ok) {
      setPillVisualStage("done", "✓ Nota salva no NexNote!");
    } else {
      throw new Error(`HTTP ${resp.status}`);
    }
  } catch (err) {
    setPillVisualStage("idle", "Erro ao enviar p/ NexNote", err.message);
  }
}

// =========================================================================
// 6. EVENTOS DE NAVEGAÇÃO E BOTÕES
// =========================================================================
function switchTab(tabKey) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabKey);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabKey}`);
  });
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.getElementById("btnTopGear").addEventListener("click", () => switchTab("settings"));
document.getElementById("btnTopNote").addEventListener("click", () => startAudioCapture({ noteMode: true }));

voicePill.addEventListener("click", (e) => {
  if (e.target === btnPillCancel) return;
  startAudioCapture({ studioMode: false });
});

btnPillCancel.addEventListener("click", (e) => {
  e.stopPropagation();
  stopAudioCapture(true);
});

btnMainMic.addEventListener("click", () => startAudioCapture({ studioMode: false }));

document.getElementById("btnRecordStudioAudio").addEventListener("click", () => {
  startAudioCapture({ studioMode: true });
});

function refreshPromptModeUI() {
  const isPm = config.cleanup_level === "prompt_mode";
  btnQuickPrompt.classList.toggle("active-prompt", isPm);
  const btnCont = document.getElementById("btnTogglePromptContinuous");
  btnCont.classList.toggle("active", isPm);
  btnCont.textContent = isPm
    ? "🔥 MODO PROMPT CONTÍNUO ATIVO (Toque p/ voltar ao Ditado Normal)"
    : "🎯 Ativar Modo Prompt Contínuo (Para todas as falas)";

  document.querySelectorAll(".submode-card").forEach((c) => {
    c.classList.toggle("active", c.dataset.cleanup === (isPm ? "smart_ai" : config.cleanup_level));
  });
}

btnQuickPrompt.addEventListener("click", () => {
  config.cleanup_level = config.cleanup_level === "prompt_mode" ? "smart_ai" : "prompt_mode";
  saveConfig();
  refreshPromptModeUI();
  setPillVisualStage("idle");
});

document.getElementById("btnTogglePromptContinuous").addEventListener("click", () => {
  config.cleanup_level = config.cleanup_level === "prompt_mode" ? "smart_ai" : "prompt_mode";
  saveConfig();
  refreshPromptModeUI();
  setPillVisualStage("idle");
});

document.querySelectorAll(".submode-card").forEach((card) => {
  card.addEventListener("click", () => {
    config.cleanup_level = card.dataset.cleanup;
    saveConfig();
    refreshPromptModeUI();
    setPillVisualStage("idle");
  });
});

document.getElementById("btnCopyText").addEventListener("click", async () => {
  if (!txtOutput.value) return;
  await navigator.clipboard.writeText(txtOutput.value);
  setPillVisualStage("done", "✓ Copiado!");
});

document.getElementById("btnShareText").addEventListener("click", async () => {
  if (!txtOutput.value) return;
  if (navigator.share) {
    try {
      await navigator.share({ title: "NexFlow", text: txtOutput.value });
    } catch (_) {}
  } else {
    await navigator.clipboard.writeText(txtOutput.value);
    alert("Texto copiado para a área de transferência!");
  }
});

document.getElementById("btnSendNexNote").addEventListener("click", async () => {
  if (!txtOutput.value.trim()) return;
  await pushNoteToNexNote(txtOutput.value.trim(), 0);
});

document.getElementById("btnClearText").addEventListener("click", () => {
  txtOutput.value = "";
});

// Carrega e salva configurações de API e NexNote
function populateSettingsInputs() {
  document.getElementById("selPromptStyle").value = config.prompt_style || "general";
  document.getElementById("selAiRoute").value = config.preferred_ai_route || "auto_rotate";
  document.getElementById("selOrModel").value = config.preferred_openrouter_model || "auto";
  document.getElementById("inpGroqKey").value = config.groq_api_key || "";
  document.getElementById("inpOpenRouterKey").value = config.openrouter_api_key || "";
  document.getElementById("inpDeepSeekKey").value = config.deepseek_api_key || "";
  document.getElementById("inpGeminiKey").value = config.gemini_api_key || "";
  document.getElementById("inpOpenAiKey").value = config.openai_api_key || "";
  document.getElementById("inpNexnoteEmail").value = config.nexnote_email || "";
  refreshNexNoteStatusUI();
}

function refreshNexNoteStatusUI() {
  const connected = Boolean(config.nexnote_token);
  document.getElementById("nexnoteStatusText").textContent = connected
    ? `✓ Conectado ao NexNote como ${config.nexnote_email}`
    : "Conecte sua conta NexNote para enviar notas por voz com 1 toque.";
  document.getElementById("btnNexnoteLogout").classList.toggle("hidden", !connected);
}

document.getElementById("btnSaveSettings").addEventListener("click", () => {
  config.prompt_style = document.getElementById("selPromptStyle").value;
  config.preferred_ai_route = document.getElementById("selAiRoute").value;
  config.preferred_openrouter_model = document.getElementById("selOrModel").value;
  config.groq_api_key = document.getElementById("inpGroqKey").value.trim();
  config.openrouter_api_key = document.getElementById("inpOpenRouterKey").value.trim();
  config.deepseek_api_key = document.getElementById("inpDeepSeekKey").value.trim();
  config.gemini_api_key = document.getElementById("inpGeminiKey").value.trim();
  config.openai_api_key = document.getElementById("inpOpenAiKey").value.trim();
  saveConfig();
  const btn = document.getElementById("btnSaveSettings");
  btn.textContent = "✓ Configurações Salvas!";
  setTimeout(() => (btn.textContent = "💾 Salvar Todas as Configurações"), 1500);
});

document.getElementById("btnNexnoteLogin").addEventListener("click", async () => {
  const email = document.getElementById("inpNexnoteEmail").value.trim();
  const password = document.getElementById("inpNexnotePass").value;
  if (!email || !password) return alert("Informe e-mail e senha do NexNote.");
  try {
    const resp = await fetch(`${NEXNOTE_API_URL}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password, device: "NexFlow (Android)" }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.token) throw new Error(data.error || "Falha no login");
    config.nexnote_token = data.token;
    config.nexnote_email = data.user?.email || email;
    saveConfig();
    document.getElementById("inpNexnotePass").value = "";
    refreshNexNoteStatusUI();
  } catch (err) {
    alert("Erro ao conectar ao NexNote: " + err.message);
  }
});

document.getElementById("btnNexnoteLogout").addEventListener("click", () => {
  config.nexnote_token = "";
  saveConfig();
  refreshNexNoteStatusUI();
});

populateSettingsInputs();
refreshPromptModeUI();
setPillVisualStage("idle");

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}
