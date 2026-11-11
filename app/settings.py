"""Configurações do usuário (settings.json na raiz do projeto, fora do git).
A chave da API fica só aqui; o navegador recebe apenas "configurada: sim/não" e os 4 últimos dígitos."""
import json
import threading

from .config import ROOT

PATH = ROOT / "settings.json"
DEFAULTS = {"separation": "local", "mvsep_key": "", "mvsep_premium": False}
METHODS = ("local", "mvsep")
_lock = threading.Lock()


def load() -> dict:
    data = load_raw()
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}


def load_raw() -> dict:
    try:   # utf-8-sig: um settings.json salvo pelo PowerShell/Bloco de Notas vem com BOM — lido
        #    como utf-8 puro dava erro, as configurações "sumiam" e o próximo salvar apagava a chave
        return json.loads(PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    """Grava por arquivo temporário: quem lê no meio nunca vê o settings.json pela metade (lido
    assim ele parecia vazio e a separação caía para "local" sem avisar)."""
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(PATH)


def remember_premium_only(variant: str) -> None:
    """Guarda variantes do MVSEP que a conta free não pode usar (evita reenviar o arquivo)."""
    with _lock:
        data = {**DEFAULTS, **load_raw()}
        blocked = set(data.get("mvsep_premium_only", []))
        blocked.add(variant)
        data["mvsep_premium_only"] = sorted(blocked)
        _write(data)


def save(update: dict) -> dict:
    with _lock:
        data = {**DEFAULTS, **load_raw()}          # preserva campos internos (ex.: variantes premium)
        if update.get("separation") in METHODS:
            data["separation"] = update["separation"]
        if "mvsep_key" in update and update["mvsep_key"] is not None:
            data["mvsep_key"] = update["mvsep_key"].strip()
        if update.get("mvsep_premium") is not None:
            data["mvsep_premium"] = bool(update["mvsep_premium"])
        _write(data)
    return data


def public() -> dict:
    s = load()
    key = s["mvsep_key"]
    return {"separation": s["separation"], "mvsep_premium": s["mvsep_premium"], "mvsep_key_set": bool(key),
            "mvsep_key_hint": f"…{key[-4:]}" if len(key) >= 4 else ""}
