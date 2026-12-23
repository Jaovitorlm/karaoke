"""Separação na nuvem pelo MVSEP (https://mvsep.com/en/full_api).

Mesma estratégia de 2 etapas da separação local, com modelos melhores e sem usar a GPU daqui:
  1) sep_type 40  BS Roformer ver. 2025.07      mix   -> voz + instrumental
  2) sep_type 49  Karaoke BS Roformer 124 bands voz   -> voz principal + backing (SDR 10.77)
Ambos estão liberados para qualquer usuário (orientation 0), então funcionam no plano free,
que permite 1 job por vez — por isso as etapas rodam em sequência.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import requests

API = "https://mvsep.com/api"
HEADERS = {"User-Agent": "karaoke-local/0.1"}
OUTPUT_FLAC = 2                                              # flac 16 bit
VOCALS_JOB = (40, {"add_opt1": "81", "add_opt2": "2"})      # BS Roformer 2025.07, overlap 50%
KARAOKE_JOB = (49, {"add_opt1": "8", "add_opt2": "0"})      # BS Roformer 124 bands; entrada já é só voz

# Variantes em ordem de qualidade. A lista pública do MVSEP não diz quais são só para premium
# (descobrimos na prática: a "8" do karaokê é). Se o MVSEP recusar por ser premium, tenta a
# próxima e lembra a recusa em settings.json para não reenviar o arquivo à toa.
VOCALS_VARIANTS = [(40, {"add_opt1": o, "add_opt2": "2"}) for o in ("81", "29", "5", "4", "3")]
KNOWN_PREMIUM_ONLY = {"49:8"}       # confirmado: recusado numa conta free (2026-11-10)
KARAOKE_VARIANTS = [(49, {"add_opt1": o, "add_opt2": "0"}) for o in ("8", "6", "7", "5", "3", "2", "1", "0")]
POLL_SECONDS = 5
JOB_TIMEOUT = 45 * 60
BUSY_RETRY_SECONDS = 60


class MvsepError(RuntimeError):
    pass


class MvsepPremiumOnly(MvsepError):
    pass


class MvsepBusy(MvsepError):
    """A conta free só aceita um arquivo por vez: ainda há outro job nosso na fila deles."""


def _variant_key(job: tuple) -> str:
    return f"{job[0]}:{job[1].get('add_opt1')}"


def create_best(token: str, src: Path, variants: list[tuple], premium: bool = False) -> tuple[str, tuple]:
    """Cria o job com a melhor variante permitida.
    Free: pula as variantes que só o premium usa (conhecidas ou aprendidas).
    Premium: tenta a melhor primeiro; se a conta recusar (não é premium de fato), desce na lista
    sem "aprender" a recusa, para voltar a usar a paga quando a conta for premium."""
    from . import settings
    blocked = set() if premium else set(settings.load_raw().get("mvsep_premium_only", [])) | KNOWN_PREMIUM_ONLY
    last = None
    for job in variants:
        if _variant_key(job) in blocked:
            continue
        try:
            return create(token, src, *job), job
        except MvsepPremiumOnly as e:
            last = e
            if not premium:
                settings.remember_premium_only(_variant_key(job))
    raise MvsepError(f"Nenhuma variante disponível no seu plano do MVSEP ({last}).")


def _ffmpeg(*args: str) -> None:
    subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def create(token: str, src: Path, sep_type: int, opts: dict) -> str:
    with open(src, "rb") as f:
        r = requests.post(f"{API}/separation/create", headers=HEADERS, timeout=900,
                          data={"api_token": token, "sep_type": sep_type, "output_format": OUTPUT_FLAC, **opts},
                          files={"audiofile": (src.name, f)})
    if r.status_code == 401:
        raise MvsepError("Chave da API do MVSEP inválida (confira em Configurações).")
    try:
        j = r.json()
    except ValueError:
        raise MvsepError(f"Resposta inesperada do MVSEP (HTTP {r.status_code}): {r.text[:200]}")
    if not j.get("success"):
        msg = (j.get("data") or {}).get("message") or "; ".join(j.get("errors") or []) or r.text[:200]
        if "limit of separations" in msg.lower():      # a mensagem também cita "premium account":
            # sem este teste, o limite do dia marcava as variantes grátis como pagas para sempre
            raise MvsepError("Limite diário de separações do MVSEP atingido. Tente de novo amanhã.")
        if "premium" in msg.lower():
            raise MvsepPremiumOnly(msg)
        if "unprocessed file" in msg.lower() or "already have" in msg.lower():
            raise MvsepBusy(msg)
        raise MvsepError(f"MVSEP recusou o envio: {msg}")
    return j["data"]["hash"]


SUMMARY_EVERY = 30      # s entre consultas da espera estimada (só enquanto o job está na fila)


def queue_wait(token: str) -> float | None:
    """Espera estimada (s) até o job mais antigo desta conta começar, segundo o MVSEP.
    None = desconhecida (o MVSEP pede para não tratar como "agora")."""
    try:
        j = requests.get(f"{API}/app/queue/summary", params={"api_token": token},
                         headers=HEADERS, timeout=20).json()
    except (requests.RequestException, ValueError):
        return None
    d = j.get("data") if isinstance(j.get("data"), dict) else j
    w = d.get("estimated_wait_seconds") if isinstance(d, dict) else None
    return float(w) if isinstance(w, (int, float)) else None


def wait(job_hash: str, on_progress, checkpoint=None, debug_path: Path | None = None,
         on_info=None, token: str | None = None) -> list[dict]:
    """Acompanha o job até terminar. Progresso: fila 0-10%, processamento 10-95%.
    `on_info(dict)` recebe o estado legível: fila (posição, total, espera estimada) ou processando."""
    t0, started = time.time(), None
    info, last_summary, est = None, 0.0, None
    tell = on_info or (lambda _: None)
    while True:
        if checkpoint:
            checkpoint()
        if time.time() - t0 > JOB_TIMEOUT:
            raise MvsepError("O MVSEP demorou demais (mais de 45 min).")
        try:
            j = requests.get(f"{API}/separation/get", params={"hash": job_hash},
                             headers=HEADERS, timeout=60).json()
        except (requests.RequestException, ValueError):
            time.sleep(POLL_SECONDS)                    # oscilação de rede: tenta de novo
            continue
        status, data = j.get("status"), j.get("data") or {}
        if status == "done":
            if debug_path:
                debug_path.write_text(json.dumps(j, ensure_ascii=False, indent=2), encoding="utf-8")
            return data.get("files") or []
        if status in ("failed", "not_found"):
            raise MvsepError(f"O MVSEP falhou: {data.get('message') or status}")
        if status == "waiting":
            on_progress(0.05)
            if token and time.time() - last_summary > SUMMARY_EVERY:
                last_summary, est = time.time(), queue_wait(token)
            new = {"state": "queue", "order": data.get("current_order"), "count": data.get("queue_count"),
                   "wait": est}
        elif status == "distributing" and data.get("all_chunks"):
            on_progress(0.1 + 0.85 * data.get("finished_chunks", 0) / data["all_chunks"])
            new = {"state": "processing", "done": data.get("finished_chunks", 0), "of": data["all_chunks"]}
        else:                                           # processing / merging: estimativa por tempo
            started = started or time.time()
            on_progress(min(0.95, 0.1 + 0.85 * (time.time() - started) / 120))
            new = {"state": "processing"}
        if new != info:
            info = new
            tell(info)
        time.sleep(POLL_SECONDS)


def _label(f: dict) -> str:
    return " ".join(str(f.get(k, "")) for k in ("type", "name", "download", "url")).lower()


def _url(f: dict) -> str | None:
    return f.get("url") or f.get("link") or f.get("download")


def _type(f: dict) -> str:
    return str(f.get("type") or "").lower()


def _split(files: list[dict], is_main) -> tuple[dict | None, dict | None]:
    """Separa a faixa principal (reconhecida por `is_main`) do complemento. O MVSEP dá nomes
    variados ao complemento ("other", "instrumental", "back vocals"...), então ele é simplesmente
    a outra faixa. Usa o campo `type`; se vier vazio, cai para o nome do arquivo/URL."""
    for key in (_type, _label):
        main = [f for f in files if is_main(key(f))]
        rest = [f for f in files if f not in main]
        if len(main) == 1 and rest:
            return main[0], rest[0]
    return None, None


def _is_vocals(t: str) -> bool:     # etapa 1: "vocals" (o resto é "other"/"instrumental")
    return "vocal" in t and "back" not in t and "instrum" not in t


def _is_lead(t: str) -> bool:       # etapa 2: "lead vocals"/"vocals" (o resto é back/other)
    return ("lead" in t or "vocal" in t) and not any(k in t for k in ("back", "instrum", "other"))


def _download(f: dict, dest: Path) -> None:
    url = _url(f)
    if not url:
        raise MvsepError(f"Arquivo sem link na resposta do MVSEP: {f}")
    with requests.get(url, headers=HEADERS, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(dest, "wb") as out:
            for chunk in r.iter_content(1 << 20):
                out.write(chunk)


def _stage(name: str, token: str, src_fn, variants: list[tuple], premium: bool, jobs: dict,
           persist, progress, checkpoint, debug_path: Path, on_info=None) -> list[dict]:
    """Roda UMA etapa garantindo no máximo um envio por música.
    `jobs` é o registro persistido no song.json: se já existe um job desta etapa, apenas
    acompanha/baixa o MESMO job (reinício do servidor, cancelamento, "tentar de novo").
    Um job novo só é criado se não houver registro — e o registro é salvo no instante do envio."""
    job = jobs.get(name)
    if not job:
        src = src_fn()
        t0 = time.time()
        while True:        # outro job desta conta ainda na fila do MVSEP: espera a vez em vez de falhar
            try:
                h, variant = create_best(token, src, variants, premium)
                break
            except MvsepBusy:
                if time.time() - t0 > JOB_TIMEOUT:
                    raise MvsepError("O MVSEP continuou ocupado com outro arquivo desta conta por 45 min.")
                if on_info:
                    on_info({"state": "busy"})
                for _ in range(BUSY_RETRY_SECONDS):
                    if checkpoint:
                        checkpoint()
                    time.sleep(1)
        job = jobs[name] = {"hash": h, "variant": _variant_key(variant), "sent_at": time.time()}
        jobs["submissions"] = jobs.get("submissions", 0) + 1
        persist()                                  # grava ANTES de esperar: nunca reenvia
        print(f"[mvsep] {name}: enviado (hash {h}, variante {job['variant']})")
    try:
        files = wait(job["hash"], progress, checkpoint, debug_path, on_info, token)
    except MvsepError:
        job["failed"] = True                       # só um clique explícito do usuário reenvia
        persist()
        raise
    job["done"] = True
    persist()
    return files


def separate(song_dir: Path, token: str, on_progress=None, checkpoint=None, premium: bool = False,
             jobs: dict | None = None, persist=None, on_info=None) -> str:
    """Gera lead.wav, backing.wav e instrumental.wav em song_dir usando o MVSEP.
    `on_info(dict)`: estado da etapa atual ({"stage": 1|2, "state": "upload"|"queue"|"processing"|
    "download", ...}) para a interface mostrar a posição na fila e a espera."""
    report = on_progress or (lambda _: None)
    tell = on_info or (lambda _: None)
    stage_info = lambda n: (lambda d: tell({"stage": n, **d}))
    jobs = jobs if jobs is not None else {}
    persist = persist or (lambda: None)
    tmp = song_dir / "_mvsep"
    tmp.mkdir(exist_ok=True)

    def flac_original() -> Path:                   # só converte se for mesmo enviar
        src = tmp / "original.flac"                # flac: metade do tamanho do wav no upload
        if not src.exists():
            _ffmpeg("-i", str(song_dir / "original.wav"), "-c:a", "flac", str(src))
        return src

    # Etapa 1: voz x instrumental
    report(0.01)
    if "stage1" not in jobs:
        tell({"stage": 1, "state": "upload"})
    files1 = _stage("stage1", token, flac_original, VOCALS_VARIANTS, premium, jobs, persist,
                    lambda p: report(0.02 + 0.45 * p), checkpoint, tmp / "resposta_etapa1.json", stage_info(1))
    vocals, instr = _split(files1, _is_vocals)
    if not vocals:
        raise MvsepError(f"Não reconheci as faixas da etapa 1: {[_type(f) or _label(f) for f in files1]}")
    tell({"stage": 1, "state": "download"})
    _download(vocals, tmp / "vocals.flac")
    _download(instr, tmp / "instrumental.flac")

    # Etapa 2: voz principal x backing (sobre a voz já isolada)
    report(0.5)
    if "stage2" not in jobs:
        tell({"stage": 2, "state": "upload"})
    files2 = _stage("stage2", token, lambda: tmp / "vocals.flac", KARAOKE_VARIANTS, premium, jobs, persist,
                    lambda p: report(0.5 + 0.45 * p), checkpoint, tmp / "resposta_etapa2.json", stage_info(2))
    lead, backing = _split(files2, _is_lead)
    if not lead:
        raise MvsepError(f"Não reconheci as faixas da etapa 2: {[_type(f) or _label(f) for f in files2]}")
    tell({"stage": 2, "state": "download"})
    _download(lead, tmp / "lead.flac")
    _download(backing, tmp / "backing.flac")

    # Converte para o formato que o resto do app usa (wav 44,1 kHz estéreo)
    # Primeiro na pasta temporária, depois move: o pipeline considera a separação concluída quando
    # os 3 .wav existem, então um .wav pela metade (queda no meio do ffmpeg) não pode aparecer lá.
    for name in ("lead", "backing", "instrumental"):
        _ffmpeg("-i", str(tmp / f"{name}.flac"), "-ar", "44100", "-ac", "2", str(tmp / f"{name}.wav"))
    for name in ("lead", "backing", "instrumental"):
        (tmp / f"{name}.wav").replace(song_dir / f"{name}.wav")
    report(1.0)
    shutil.rmtree(tmp, ignore_errors=True)
    return ", ".join(jobs[s]["variant"] for s in ("stage1", "stage2"))   # ex.: "40:81, 49:6"
