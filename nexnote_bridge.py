"""
Ponte NexFlow -> NexNote.

Salva o que você ditou (Alt + N) como nota na sua conta do NexNote, a mesma do
celular, do tablet e do site. Usa a API que o NexNote já tem (login e /api/sync),
sem nada novo no servidor.

- A senha nunca fica guardada: o login troca e-mail e senha por um token, que vai
  para o config.json (que não vai para o Git).
- Sem internet, a nota espera em nexnote_outbox.json e sobe na próxima vez.
"""

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from config import BASE_DIR

DEFAULT_API_URL = "https://nexnote.nexbrand.com.br"
OUTBOX_PATH = BASE_DIR / "nexnote_outbox.json"
DEVICE_NAME = "NexFlow (Windows)"
# Cursor alto: o servidor só guarda a nota e não devolve as notas da conta inteira.
_NO_PULL_CURSOR = 9007199254740991
_TIMEOUT_S = 12

_outbox_lock = threading.Lock()


class NexNoteAuthError(Exception):
    """Token ausente, vencido ou revogado: é preciso entrar de novo."""


class NexNoteNetworkError(Exception):
    """Servidor fora do ar ou sem internet."""


def api_url(config: Dict[str, Any]) -> str:
    return (config.get("nexnote_api_url") or DEFAULT_API_URL).rstrip("/")


def is_connected(config: Dict[str, Any]) -> bool:
    return bool(config.get("nexnote_token"))


def _request(method: str, url: str, body: Optional[dict] = None, token: str = "") -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "NexFlow-Windows")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", "")
        except Exception:
            msg = ""
        if e.code == 401:
            raise NexNoteAuthError(msg or "Entre na sua conta do NexNote de novo.")
        raise NexNoteNetworkError(msg or f"O NexNote respondeu com erro {e.code}.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise NexNoteNetworkError(f"Sem conexão com o NexNote ({e}).")


def login(email: str, password: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """Entra na conta e guarda só o token no config (a senha não é guardada)."""
    res = _request(
        "POST",
        f"{api_url(config)}/api/auth/login",
        {"email": email.strip(), "password": password, "device": DEVICE_NAME},
    )
    token = res.get("token")
    if not token:
        raise NexNoteAuthError(res.get("error") or "Não foi possível entrar.")
    user = res.get("user") or {}
    config["nexnote_token"] = token
    config["nexnote_email"] = user.get("email") or email.strip()
    config["nexnote_name"] = user.get("name") or ""
    return user


def logout(config: Dict[str, Any]) -> None:
    token = config.get("nexnote_token") or ""
    if token:
        try:
            _request("POST", f"{api_url(config)}/api/auth/logout", {}, token)
        except Exception:
            pass
    for key in ("nexnote_token", "nexnote_email", "nexnote_name"):
        config.pop(key, None)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _title_from(text: str) -> str:
    first = text.strip().split("\n")[0]
    for sep in ".!?":
        if sep in first:
            first = first.split(sep)[0]
    first = first.strip()[:48].strip()
    return first or "Nota ditada"


def _clock(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def build_note(text: str, duration_s: float = 0.0) -> Dict[str, Any]:
    """Mesmo formato da nota rápida do app (makeSimpleManualNote no NexNote)."""
    clean = text.strip()
    now = _iso_now()
    return {
        "id": f"note-{int(time.time() * 1000)}-nf",
        "sourceType": "text",
        "polishStyle": "idea",
        "folderId": "folder-ideas",
        "pinned": False,
        "color": "butter",
        "createdAt": now,
        "updatedAt": now,
        "scheduledDate": None,
        "calendarEventId": None,
        "audioUri": None,
        "imageUri": None,
        "audioDurationSeconds": round(float(duration_s or 0), 1),
        "aiProvider": "manual",
        "wordCount": len(clean.split()),
        "fullTranscriptText": clean,
        "transcript": [
            {"id": "seg-1", "speaker": "A", "timestamp": "00:00:00", "seconds": 0, "text": clean}
        ],
        "structured": {
            "emoji": "",
            "title": _title_from(clean),
            "evaluationHeading": "",
            "evaluationText": "",
            "generalSummary": clean,
            "sections": [],
            "keyPoints": [],
            "nextSteps": [],
            "risks": [],
            "deadlines": [],
            "metrics": [],
            "synthesisTable": [],
            "suggestedTags": ["ditado", "computador"],
            "suggestedDueInDays": None,
        },
        "chatHistory": [],
    }


def _push(notes: List[Dict[str, Any]], config: Dict[str, Any]) -> None:
    token = config.get("nexnote_token") or ""
    if not token:
        raise NexNoteAuthError("Conecte o NexFlow à sua conta do NexNote.")
    _request(
        "POST",
        f"{api_url(config)}/api/sync",
        {"cursor": _NO_PULL_CURSOR, "notes": notes, "deletedNoteIds": []},
        token,
    )


def _read_outbox() -> List[Dict[str, Any]]:
    try:
        data = json.loads(OUTBOX_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_outbox(items: List[Dict[str, Any]]) -> None:
    try:
        if items:
            OUTBOX_PATH.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        elif OUTBOX_PATH.exists():
            OUTBOX_PATH.unlink()
    except Exception as e:
        print(f"[NexNote] Erro ao gravar a fila: {e}")


def pending_count() -> int:
    with _outbox_lock:
        return len(_read_outbox())


def flush_outbox(config: Dict[str, Any]) -> int:
    """Tenta subir as notas que ficaram esperando. Devolve quantas subiram."""
    with _outbox_lock:
        items = _read_outbox()
        if not items or not is_connected(config):
            return 0
        try:
            _push(items, config)
        except (NexNoteAuthError, NexNoteNetworkError):
            return 0
        _write_outbox([])
        return len(items)


def save_note(text: str, duration_s: float, config: Dict[str, Any]) -> Tuple[str, str]:
    """
    Salva a nota. Devolve (situação, mensagem curta para a pílula):
    - ("sent", ...)   foi para a conta;
    - ("queued", ...) ficou na fila (sem internet ou sem login) e sobe depois.
    """
    note = build_note(text, duration_s)
    with _outbox_lock:
        items = _read_outbox() + [note]
        try:
            _push(items, config)
            _write_outbox([])
            return "sent", "✓ Nota salva"
        except NexNoteAuthError:
            _write_outbox(items)
            return "queued", "Entre no NexNote"
        except NexNoteNetworkError:
            _write_outbox(items)
            return "queued", "Sem internet: na fila"
