"""Fila de processamento automático: download -> separação -> letra -> gabarito de pitch.

Cada música vive em library/<youtube_id>/ com um song.json de estado. Os passos são
idempotentes (pulam se o arquivo já existe), então reprocessar/retomar é seguro.
"""
import json
import queue
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import aligner, audio_fx, covers, genre, lyrics, mvsep, names, pitch, separation, settings, youtube
from .config import DURATION_TOL, LIBRARY, STEMS
from .events import bus


def song_dir(song_id: str) -> Path:
    return LIBRARY / song_id


# Leitura e gravação do song.json passam pela mesma trava: o worker e as rotas da API mexem nele
# de threads diferentes (e no Windows trocar um arquivo que outra thread está lendo dá erro).
_io = threading.RLock()


def load(song_id: str) -> dict | None:
    f = song_dir(song_id) / "song.json"
    with _io:
        try:
            return json.loads(f.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as e:        # arquivo corrompido não derruba a biblioteca toda
            print(f"[pipeline] song.json ilegível em {f.parent.name}: {e}")
            return None


def save(meta: dict) -> None:
    d = song_dir(meta["id"])
    with _io:
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "song.json.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(d / "song.json")


def list_songs() -> list[dict]:
    songs = [m for d in LIBRARY.iterdir() if d.is_dir() and (m := load(d.name))]
    return sorted(songs, key=lambda m: m.get("added", 0), reverse=True)


def stems_ready(d: Path) -> bool:
    return all((d / f"{s}.wav").exists() for s in STEMS)


MISFIT = 0.3        # fração de versos ruins a partir da qual a letra do LRCLIB não é desta gravação


def misfit(lines: list[dict]) -> float:
    """Fração dos versos que não encaixaram na voz: sem confiança ou espremidos (menos de 0,1 s por
    palavra). Letra certa fica abaixo de 0,2; a de outra gravação da mesma música passa de 0,4."""
    bad = sum(l["conf"] < 0.15 or l["end"] - l["start"] < 0.1 * max(3, len(l["words"])) for l in lines)
    return bad / len(lines) if lines else 0.0


TRY_OTHER = 0.15    # a partir daqui vale testar outra letra do LRCLIB (é rápido: a voz já foi analisada)
MIN_GAIN = 0.05     # e a nova só entra se melhorar pelo menos isto


class Cancelled(Exception):
    pass


ACTIVE = {"queued", "downloading", "separating", "lyrics", "transcribing", "aligning", "pitch", "cancelling"}

# Fatia da barra de progresso total ocupada por cada etapa (a separação na GPU domina o tempo).
STEP_RANGE = {
    "downloading": (0.00, 0.10), "separating": (0.10, 0.84),
    "lyrics": (0.84, 0.87), "aligning": (0.87, 0.94), "pitch": (0.94, 1.00),
    # transcrição é um job à parte (faixas já prontas): ocupa quase toda a barra
    "transcribing": (0.00, 0.85),
}


STEPS = ("downloading", "separating", "lyrics", "aligning", "pitch")   # ordem de uma música nova

# Duração típica de cada etapa para uma música de 4 min (s). Valem até haver medições: cada etapa
# concluída atualiza a média (library/_stats.json). A espera na fila do MVSEP varia muito com o
# horário (2 min de madrugada, 30+ no fim da manhã), então ela é a parte menos previsível.
REF_SECONDS = 240
DEFAULT_STEP = {"downloading": 25, "separating_mvsep": 900, "separating_local": 720, "lyrics": 6,
                "transcribing": 90, "aligning": 25, "pitch": 20}
SCALES = {"separating_local", "transcribing", "aligning", "pitch"}    # proporcionais à duração
MVSEP_PROCESSING = 90         # s de processamento por etapa do MVSEP depois de sair da fila


class StepStats:
    """Média móvel do tempo de cada etapa (persistida)."""
    PATH = LIBRARY / "_stats.json"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        try:
            self.data = {**DEFAULT_STEP, **json.loads(self.PATH.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            self.data = dict(DEFAULT_STEP)

    def expected(self, key: str, dur: float) -> float:
        v = self.data.get(key, 10)
        return v * (dur / REF_SECONDS) if key in SCALES else v

    def record(self, key: str, seconds: float, dur: float) -> None:
        if key not in DEFAULT_STEP or seconds <= 0:
            return
        v = seconds * (REF_SECONDS / dur) if key in SCALES else seconds
        with self._lock:
            self.data[key] = round(0.6 * self.data.get(key, v) + 0.4 * v, 1)
            try:
                tmp = self.PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
                tmp.replace(self.PATH)
            except OSError:
                pass


class Ticker:
    """Progresso estimado por tempo, para etapas sem contador próprio (vai até 95% e espera)."""
    def __init__(self, report, expected: float) -> None:
        self.report, self.expected, self._stop = report, max(1.0, expected), threading.Event()

    def __enter__(self):
        t0 = time.time()

        def run():
            while not self._stop.wait(0.5):
                self.report(min(0.95, (time.time() - t0) / self.expected))
        threading.Thread(target=run, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop.set()


class Pipeline:
    def __init__(self) -> None:
        # Duas filas: a pesada (download + separação, que no MVSEP pode esperar minutos na fila
        # deles) e a leve (letra, transcrição, alinhamento, gabarito). Assim um realinhamento de
        # segundos não fica preso atrás da separação de outra música.
        self.q: queue.Queue[str] = queue.Queue()         # pesada
        self.q_light: queue.Queue[str] = queue.Queue()   # leve (faixas já separadas)
        self.current: set[str] = set()                   # músicas sendo processadas agora
        self.gpu = threading.Lock()                      # 4 GB de VRAM: uma etapa de GPU por vez
        self._cancel: dict[str, bool] = {}       # id -> excluir depois de cancelar?
        self.live: dict[str, dict] = {}          # id -> o meta em uso pelo worker (ver update)
        self._restart: dict[str, dict] = {}      # id -> campos a aplicar ao recomeçar (ver _requeue)
        self._lock = threading.Lock()
        self.progress: dict[str, float] = {}     # id -> 0..1 (só em memória)
        self._last_pub: dict[str, float] = {}
        self.stats = StepStats()
        self._step: dict[str, tuple[str, float]] = {}   # id -> (etapa atual, início)
        self.mvsep_info: dict[str, dict] = {}            # id -> estado da fila do MVSEP
        self.running: dict[str, str | None] = {"heavy": None, "light": None}
        threading.Thread(target=self._loop, args=(self.q,), daemon=True).start()
        threading.Thread(target=self._loop, args=(self.q_light,), daemon=True).start()
        # Retoma o que ficou pela metade, na ordem em que foi pedido — e antes de tudo quem já tem
        # job no MVSEP (a conta free aceita um arquivo por vez: enviar outra música antes de a
        # primeira sair da fila deles era recusado e ela ficava em "erro").
        pending = sorted(list_songs(), key=lambda m: (not (m.get("mvsep_jobs") or {}).get("stage1"),
                                                      m.get("added", 0)))
        for m in pending:
            if m["status"] == "cancelling":
                self._set(m, "cancelled", error="Cancelado")
            elif m["status"] in ACTIVE:
                self._set(m, "queued")
                self._enqueue(m["id"])
        self.backfill_genres()
        threading.Thread(target=self.housekeeping, daemon=True).start()

    def housekeeping(self) -> None:
        """Ao iniciar: apaga o que sobrou de separações interrompidas nas músicas já prontas e as
        versões de tom/andamento que ninguém usa há um mês."""
        for m in list_songs():
            if m["status"] == "ready":
                for tmp in ("_sep", "_mvsep"):
                    shutil.rmtree(song_dir(m["id"]) / tmp, ignore_errors=True)
            audio_fx.prune(song_dir(m["id"]))

    def _enqueue(self, song_id: str) -> None:
        (self.q_light if stems_ready(song_dir(song_id)) else self.q).put(song_id)

    def add(self, url: str, info: dict | None = None) -> dict:
        vid = youtube.video_id(url)
        if not vid:
            raise ValueError("URL do YouTube inválida")
        meta = load(vid)
        if meta:
            # Já existe. Em "erro": tenta de novo a MESMA música — recriar o song.json perdia a capa,
            # o gênero e o registro do MVSEP (e aí o arquivo era enviado outra vez).
            return self.retry(vid) if meta["status"] == "error" else meta
        if why := youtube.too_long(info or {}):
            raise ValueError(why)
        meta = {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": vid,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                "status": "queued", "added": time.time(), **(info or {})}
        if meta["title"] != vid:
            meta.update(names.clean(meta))        # nome e artista já no formato da biblioteca
        save(meta)
        self._enqueue(vid)
        if meta.get("artist") and "genre" not in meta:     # já entra na aba certa, sem esperar o preparo
            threading.Thread(target=self._early_genre, args=(dict(meta),), daemon=True).start()
        return meta

    def _early_genre(self, meta: dict) -> None:
        try:
            g = genre.detect(meta, list_songs())
        except Exception:
            return                                    # o palpite do fim do preparo tenta de novo
        with self._lock:
            now = self.live.get(meta["id"]) or load(meta["id"])
            if not g or not now or "genre" in now:    # não achou, foi excluída ou já escolheram
                return
            now["genre"] = g
            save(now)
        bus.publish({"type": "status", "id": meta["id"], "status": now["status"]})

    def update(self, song_id: str, **fields) -> dict:
        """Altera campos do song.json. Se a música está sendo processada, altera o meta que o
        worker tem em memória — senão a próxima gravação dele desfaria a mudança."""
        with self._lock:
            meta = self.live.get(song_id) or load(song_id)
            meta.update(fields)
            save(meta)
        return meta

    def _requeue(self, song_id: str, drop: tuple[str, ...] = (), **fields) -> dict:
        """(Re)coloca a música na fila, apagando antes os arquivos `drop` (os que devem ser
        refeitos). Se ela está sendo processada AGORA (ex.: letra editada durante o alinhamento),
        o worker é interrompido no próximo ponto seguro e recomeça com os novos campos — antes
        o pedido se perdia e a música terminava "pronta" com o resultado antigo."""
        with self._lock:
            meta = self.live.get(song_id)
            if meta is not None:
                pending = self._restart.setdefault(song_id, {"_drop": set()})
                pending.update(fields)
                pending["_drop"].update(drop)
                self._cancel.setdefault(song_id, False)
                return {**meta, **fields}
        for name in drop:
            (song_dir(song_id) / name).unlink(missing_ok=True)
        meta = load(song_id)
        self._set(meta, "queued", **fields)
        self._enqueue(song_id)
        return meta

    def retry(self, song_id: str) -> dict:
        meta = load(song_id)
        # "Tentar MVSep de novo" = consentimento para reenviar SÓ as etapas que o MVSEP marcou
        # como falhas. Etapas concluídas ou ainda em andamento lá são retomadas, nunca reenviadas.
        jobs = meta.get("mvsep_jobs") or {}
        for stage in ("stage1", "stage2"):
            if (jobs.get(stage) or {}).get("failed"):
                jobs.pop(stage)
        return self._requeue(song_id, mvsep_jobs=jobs, error=None, mvsep_failed=False, separation_note=None)

    def set_lyrics(self, song_id: str, text: str, source: str, **fields) -> dict:
        """Grava a letra escolhida (LRCLIB, colada ou editada) e refaz só o alinhamento."""
        (song_dir(song_id) / "lyrics.lrc").write_text(text, encoding="utf-8")
        self.update(song_id, lyrics_source=source, needs_lyrics=False, **fields)
        return self.realign(song_id)

    def accept_lyrics(self, song_id: str) -> dict:
        """"Usar a transcrição assim mesmo": libera a música para cantar."""
        meta = self.update(song_id, needs_lyrics=False)
        bus.publish({"type": "status", "id": song_id, "status": meta["status"]})
        return meta

    def transcribe(self, song_id: str) -> dict:
        """Gera a letra pela voz (Whisper) e alinha."""
        return self._requeue(song_id, drop=("lyrics.lrc", "lyrics.json"), transcribe=True, error=None)

    def realign(self, song_id: str) -> dict:
        """Refaz só o alinhamento palavra-a-palavra (ex.: depois de editar a letra)."""
        return self._requeue(song_id, drop=("lyrics.json",), error=None)

    def cancel(self, song_id: str, delete: bool = False) -> dict | None:
        """Na fila: cancela na hora. Em processamento: interrompe no próximo ponto seguro
        (download e alinhamento param quase na hora; a separação termina a etapa atual)."""
        with self._lock:
            running = song_id in self.current
            if running:
                self._restart.pop(song_id, None)             # cancelar vence um recomeço pendente
                self._cancel[song_id] = delete or self._cancel.get(song_id, False)
        meta = load(song_id)
        if running:
            self._set(meta, "cancelling")
            return meta
        if delete:
            self._remove(song_id)
            return None
        if meta and meta["status"] in ACTIVE:
            self._set(meta, "cancelled", error="Cancelado")
        return meta

    def delete(self, song_id: str) -> None:
        self.cancel(song_id, delete=True)

    def _remove(self, song_id: str) -> None:
        shutil.rmtree(song_dir(song_id), ignore_errors=True)
        bus.publish({"type": "deleted", "id": song_id})

    def checkpoint(self, song_id: str) -> None:
        if song_id in self._cancel:
            raise Cancelled()

    def _set(self, meta: dict, status: str, **kw) -> None:
        if status not in ("cancelling", "cancelled") and meta["id"] in self._cancel:
            raise Cancelled()                     # todo início de etapa é um ponto de cancelamento
        meta.update(status=status, **kw)
        save(meta)
        self._time_step(meta, status)
        if status in STEP_RANGE:
            self.progress[meta["id"]] = STEP_RANGE[status][0]
        elif status not in ("cancelling",):
            self.progress.pop(meta["id"], None)
        bus.publish({"type": "status", "id": meta["id"], "status": status, "error": meta.get("error"),
                     "progress": self.progress.get(meta["id"]), **self.eta_info(meta)})

    def guess_genre(self, meta: dict) -> None:
        """Palpite do gênero (iTunes). Grava "" se não achar, para não perguntar de novo."""
        try:
            meta["genre"] = genre.detect(meta, list_songs())
        except Exception as e:                    # sem internet etc.: tenta de novo na próxima vez
            print(f"[gênero] {meta['id']}: {e}")
            return
        save(meta)

    def guess_cover(self, meta: dict) -> None:
        """Troca sozinho a foto ruim do YouTube pela capa oficial. Nunca mexe em capa já escolhida."""
        if meta.get("cover") or meta.get("cover_checked"):
            return
        try:
            url = covers.auto(meta)
        except Exception as e:                    # sem internet etc.: tenta de novo na próxima vez
            print(f"[capa] {meta['id']}: {e}")
            return
        with self._lock:                          # a música pode estar em uso ou ter ganhado capa à mão
            m = self.live.get(meta["id"]) or load(meta["id"])
            if m and not m.get("cover"):
                m["cover_checked"] = True
                if url:
                    m["cover"] = url
                save(m)

    def backfill_genres(self) -> None:
        """Músicas antigas, sem gênero: preenche em segundo plano ao iniciar."""
        def run():
            for m in list_songs():
                if "genre" not in m and m["status"] == "ready":
                    try:
                        g = genre.detect(m, list_songs())
                    except Exception:
                        return                    # sem internet: fica para a próxima
                    self.update(m["id"], genre=g)
            for m in list_songs():
                if m["status"] == "ready":
                    self.guess_cover(m)
            bus.publish({"type": "status", "id": "", "status": "genres"})
        threading.Thread(target=run, daemon=True).start()

    def _time_step(self, meta: dict, status: str) -> None:
        """Mede a etapa que acabou de terminar (só se terminou bem: a próxima começou)."""
        sid = meta["id"]
        prev = self._step.pop(sid, None)
        if prev and prev[0] != status and status not in ("error", "cancelling", "cancelled", "queued"):
            self.stats.record(self._step_key(prev[0], meta), time.time() - prev[1], meta.get("duration") or 240)
        if prev and prev[0] == "separating":
            self.mvsep_info.pop(sid, None)
        if status in STEP_RANGE:
            self._step[sid] = prev if prev and prev[0] == status else (status, time.time())

    @staticmethod
    def _step_key(step: str, meta: dict) -> str:
        if step == "separating":
            local = meta.get("force_local") or settings.load()["separation"] != "mvsep"
            return "separating_local" if local else "separating_mvsep"
        return step

    # ------------------------------------------------------------- previsão
    def _todo(self, meta: dict) -> list[str]:
        """Etapas que ainda faltam para uma música que ainda não começou (pelos arquivos que tem)."""
        d = song_dir(meta["id"])
        out = []
        if not stems_ready(d):
            if not (d / "original.wav").exists():
                out.append("downloading")
            out.append("separating")
        if not (d / "lyrics.lrc").exists():
            out.append("transcribing" if meta.get("transcribe") else "lyrics")
        if not (d / "lyrics.json").exists():
            out.append("aligning")
        if not pitch.is_current(d):
            out.append("pitch")
        return out

    def _remaining_running(self, meta: dict) -> float:
        sid, dur = meta["id"], meta.get("duration") or 240
        step, t0 = self._step.get(sid, (meta["status"], time.time()))
        elapsed = time.time() - t0
        key = self._step_key(step, meta)
        info = self.mvsep_info.get(sid)
        if key == "separating_mvsep" and info:
            # fila do MVSEP: usa a espera informada por eles; a etapa 2 ainda passa pela fila de novo
            half = self.stats.expected(key, dur) / 2
            here = (info.get("wait") or half) + MVSEP_PROCESSING if info.get("state") == "queue" else MVSEP_PROCESSING
            rem = here + (half if info.get("stage", 1) == 1 else 0)
        else:
            exp = self.stats.expected(key, dur)
            rem = max(exp - elapsed, 0)
            lo, hi = STEP_RANGE.get(step, (0, 1))
            frac = (self.progress.get(sid, lo) - lo) / (hi - lo) if hi > lo else 0
            if frac > 0.15:                           # ritmo observado nesta própria etapa
                rem = (rem + elapsed / frac * (1 - frac)) / 2
        later = []
        if step in STEPS:
            later = [s for s in STEPS[STEPS.index(step) + 1:] if s in self._todo(meta)]
        return max(3.0, rem) + sum(self.stats.expected(self._step_key(s, meta), dur) for s in later)

    def _full(self, meta: dict) -> float:
        dur = meta.get("duration") or 240
        return sum(self.stats.expected(self._step_key(s, meta), dur) for s in self._todo(meta))

    def eta_info(self, meta: dict) -> dict:
        """{"eta": segundos até ficar pronta, "ahead": músicas antes na fila, "mvsep": estado}"""
        return self.queue_info().get(meta["id"], {})

    def queue_info(self) -> dict[str, dict]:
        """Previsão para todas as músicas em processamento ou na fila."""
        out: dict[str, dict] = {}
        for name, q in (("heavy", self.q), ("light", self.q_light)):
            t = 0.0
            run = self.running.get(name)
            if run and (m := self.live.get(run)):
                t = self._remaining_running(m)
                out[run] = {"eta": round(t), "ahead": 0, "mvsep": self.mvsep_info.get(run)}
            seen = set()
            ahead = 1 if run else 0
            for sid in list(q.queue):
                if sid in seen or sid in out:
                    continue
                seen.add(sid)
                m = load(sid)
                if not m or m["status"] != "queued":
                    continue
                t += self._full(m)
                out[sid] = {"eta": round(t), "ahead": ahead}
                ahead += 1
        return out

    def _reporter(self, meta: dict, step: str):
        """Função frac(0..1) da etapa → progresso total, publicado no máximo ~3x/s."""
        lo, hi = STEP_RANGE[step]

        def report(frac: float) -> None:
            p = lo + (hi - lo) * max(0.0, min(1.0, frac))
            if p <= self.progress.get(meta["id"], 0):
                return                            # nunca anda para trás
            self.progress[meta["id"]] = p
            now = time.time()
            if now - self._last_pub.get(meta["id"], 0) > 0.33 or frac >= 1:   # por música (2 filas)
                self._last_pub[meta["id"]] = now
                self._publish_progress(meta, step)
        return report

    def _publish_progress(self, meta: dict, step: str) -> None:
        p = self.progress.get(meta["id"])
        bus.publish({"type": "progress", "id": meta["id"], "status": step,
                     "progress": round(p, 4) if p is not None else None, **self.eta_info(meta)})

    def _mvsep_info(self, meta: dict):
        def tell(info: dict) -> None:            # mudou a posição na fila / começou a processar
            self.mvsep_info[meta["id"]] = info
            self._publish_progress(meta, "separating")
        return tell

    def _loop(self, q: queue.Queue) -> None:
        worker = "heavy" if q is self.q else "light"
        while True:
            song_id = q.get()
            meta = load(song_id)
            if not meta or meta["status"] != "queued":   # excluída/cancelada/já em andamento
                continue
            with self._lock:
                if song_id in self.current:              # a outra fila já pegou esta música
                    continue
                self.current.add(song_id)
                self.live[song_id] = meta
            self.running[worker] = song_id
            try:
                self._process(meta)
            except Cancelled:
                pass
            except youtube.TooLong as e:             # recusado antes de baixar: só o motivo
                self._set(meta, "error", error=str(e))
            except Exception as e:
                if song_id not in self._cancel:
                    traceback.print_exc()
                    self._set(meta, "error", error=f"{type(e).__name__}: {e}")
            finally:
                self.running[worker] = None
                self._step.pop(song_id, None)
                self.mvsep_info.pop(song_id, None)
                with self._lock:
                    self.current.discard(song_id)
                    self.live.pop(song_id, None)
                    delete = self._cancel.pop(song_id, None)
                    restart = self._restart.pop(song_id, None)
                if delete is True:
                    self._remove(song_id)
                elif restart is not None:            # pedido que chegou durante o processamento
                    for fname in restart.pop("_drop"):
                        (song_dir(song_id) / fname).unlink(missing_ok=True)
                    self._set(meta, "queued", **restart)
                    self._enqueue(song_id)
                elif delete is False:
                    self._set(meta, "cancelled", error="Cancelado")

    def _separate(self, meta: dict, d: Path) -> None:
        """MVSEP (nuvem) se configurado. Se falhar, NÃO cai sozinho para o PC: a música para com
        o motivo e o usuário escolhe "Tentar MVSep de novo" ou "Separar no PC"."""
        cfg = settings.load()
        if cfg["separation"] == "mvsep" and cfg["mvsep_key"] and not meta.get("force_local"):
            try:
                jobs = meta.setdefault("mvsep_jobs", {})     # registro persistente: 1 envio por etapa
                meta["mvsep_variants"] = mvsep.separate(
                    d, cfg["mvsep_key"], self._reporter(meta, "separating"),
                    lambda: self.checkpoint(meta["id"]), premium=cfg["mvsep_premium"],
                    jobs=jobs, persist=lambda: save(meta), on_info=self._mvsep_info(meta))
            except Cancelled:
                raise
            except Exception as e:
                traceback.print_exc()
                meta["mvsep_failed"] = True
                raise RuntimeError(f"MVSEP: {e}") from e
            meta.update(separation_method="mvsep", mvsep_failed=False, separation_note=None)
            save(meta)
            return
        with self.gpu:                               # separação local usa a GPU toda
            separation.separate(d, self._reporter(meta, "separating"))
        meta.update(separation_method="local", mvsep_failed=False, force_local=False)
        save(meta)

    def use_local(self, song_id: str) -> dict:
        """Escolha do usuário depois de uma falha do MVSEP: separar nesta máquina."""
        return self._requeue(song_id, force_local=True, mvsep_failed=False, error=None)

    def _other_edition(self, meta: dict, d: Path, data: dict) -> dict:
        """A letra pode ser de outra edição da música (intro mais longa, estrofe a mais). Testa as
        que mais batem com o que é cantado, sincronizando só pela voz, e fica com a melhor."""
        names_ = ("lyrics.lrc", "lyrics.json", "lyrics.words.lrc")
        keep = {n: (d / n).read_bytes() for n in names_ if (d / n).exists()}
        try:
            heard = [w[0] for w in aligner.heard_words(d)]
            for text in lyrics.alternatives(meta, (d / "lyrics.lrc").read_text(encoding="utf-8"), heard):
                (d / "lyrics.lrc").write_text(text, encoding="utf-8")
                with self.gpu:
                    try:
                        new = aligner.align(d)
                    finally:
                        aligner.unload()
                if misfit(new["lines"]) <= misfit(data["lines"]) - MIN_GAIN:
                    data, keep = new, {n: (d / n).read_bytes() for n in names_}
                    print(f"[letra] {meta['id']}: outra edição encaixou melhor na voz")
        except Exception:
            traceback.print_exc()
        for n, content in keep.items():
            (d / n).write_bytes(content)
        return data

    def _swap_misfit(self, meta: dict, d: Path, data: dict, on_line) -> dict:
        """A letra do LRCLIB não encaixou (outra versão, refrões a mais): tenta a transcrição da voz
        e fica com a que encaixar melhor."""
        names_ = ("lyrics.lrc", "lyrics.json", "lyrics.words.lrc")
        old = {n: (d / n).read_bytes() for n in names_ if (d / n).exists()}
        try:
            with self.gpu:
                text, quality = lyrics.transcribe_lrc(d / "lead.wav", with_quality=True)
                if text.strip() and quality["ok"]:
                    (d / "lyrics.lrc").write_text(text, encoding="utf-8")
                    try:
                        new = aligner.align(d, on_line)
                    finally:
                        aligner.unload()
                    if misfit(new["lines"]) < misfit(data["lines"]):
                        print(f"[letra] {meta['id']}: a do LRCLIB não encaixava; ficou a transcrição da voz")
                        meta.update(lyrics_source="whisper", lyrics_quality=quality, needs_lyrics=False)
                        return new
        except Cancelled:
            raise
        except Exception:
            traceback.print_exc()
        for n, content in old.items():
            (d / n).write_bytes(content)
        return data

    def _process(self, meta: dict) -> None:
        d = song_dir(meta["id"])

        stems_ok = stems_ready(d)
        if not stems_ok and not (d / "original.wav").exists():
            self._set(meta, "downloading")
            stop = lambda: self.checkpoint(meta["id"])
            report = self._reporter(meta, "downloading")
            got = {k: v for k, v in youtube.download(meta["url"], d, stop, report).items() if v}
            if meta.get("title") not in (None, meta["id"]):
                got.pop("title", None)            # mantém o título que veio da busca
            meta.update(got)
            if not meta.get("names_edited"):      # corrigido à mão durante o download: não mexe
                meta.update(names.clean(meta))
            save(meta)

        dur = meta.get("duration") or 240
        # Separação SÓ quando as faixas não existem. Letra, transcrição e realinhamento nunca
        # passam por aqui com as faixas prontas — logo nunca disparam envio ao MVSEP.
        if not stems_ok and not meta.get("transcribe"):
            self._set(meta, "separating")
            self._separate(meta, d)
        elif not stems_ok:
            raise RuntimeError("Faixas separadas não encontradas; use \"Tentar de novo\" para separar.")

        if not (d / "lyrics.lrc").exists():
            # Automático, em ordem de confiança: LRCLIB sincronizada → LRCLIB sem tempo → Whisper.
            found = None
            if not meta.get("transcribe"):
                self._set(meta, "lyrics")
                found = lyrics.auto_lrc(meta, DURATION_TOL)
            if found:
                (d / "lyrics.lrc").write_text(found[0], encoding="utf-8")
                meta.update(lyrics_source=found[1], lyrics_quality=None, needs_lyrics=False)
            else:
                self._set(meta, "transcribing")
                report = self._reporter(meta, "transcribing")
                with self.gpu:
                    text, quality = lyrics.transcribe_lrc(d / "lead.wav", report, with_quality=True)
                if text.strip():
                    (d / "lyrics.lrc").write_text(text, encoding="utf-8")
                # qualidade duvidosa: fica pronta, mas abre a escolha da letra antes de cantar
                meta.update(lyrics_source="whisper", lyrics_quality=quality,
                            needs_lyrics=not (text.strip() and quality["ok"]))
            meta["transcribe"] = False
            save(meta)

        # Sem letra a música fica pronta mesmo assim (dá para ouvir); o usuário escolhe a letra depois.
        if (d / "lyrics.lrc").exists() and not (d / "lyrics.json").exists():
            self._set(meta, "aligning")
            report = self._reporter(meta, "aligning")

            def on_line(i: int, total: int, line: dict) -> None:
                self.checkpoint(meta["id"])
                report((i + 1) / total)
                bus.publish({"type": "align", "id": meta["id"], "index": i, "total": total, "line": line})

            with self.gpu:                           # descarrega dentro da trava (a outra fila espera)
                try:
                    data = aligner.align(d, on_line)
                finally:
                    aligner.unload()
            if str(meta.get("lyrics_source")).startswith("lrclib") and misfit(data["lines"]) >= TRY_OTHER:
                data = self._other_edition(meta, d, data)
                if misfit(data["lines"]) >= MISFIT:
                    data = self._swap_misfit(meta, d, data, on_line)
            confs = [l["conf"] for l in data["lines"]]
            meta["align_conf"] = round(sum(confs) / len(confs), 3) if confs else 0
            if meta.get("lyrics_source") != "whisper":   # whisper: mantém a decisão da qualidade
                meta["needs_lyrics"] = False

        if not pitch.is_current(d):
            self._set(meta, "pitch")
            with Ticker(self._reporter(meta, "pitch"), 0.09 * dur):     # medido: ~21 s para 4 min
                pitch.extract(d)

        if "genre" not in meta:
            self.guess_genre(meta)
        self.guess_cover(meta)

        try:            # áudio leve da TV/celular já pronto quando a música é escolhida
            audio_fx.mix(d, "guide")             # a TV começa com a voz guia ligada
        except Exception:
            traceback.print_exc()                # não impede a música de ficar pronta (refaz ao tocar)

        # O áudio original só serve para separar; com as 3 faixas prontas é ~50 MB parados por música.
        (d / "original.wav").unlink(missing_ok=True)
        self._set(meta, "ready", error=None)
