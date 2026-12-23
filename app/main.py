"""Servidor web local do karaokê.

    python -m app.main            só neste PC (http://127.0.0.1:8000)
    python -m app.main --festa    também pela internet (túnel HTTPS) para a TV e os celulares
"""
import asyncio
import json
import socket
import re
import time

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import access, audio_fx, covers, lyrics, pipeline, settings, tunnel, youtube
from .config import HOST, PORT, STEMS, WEB_DIR
from .events import bus

app = FastAPI(title="Karaokê local")
jobs = pipeline.Pipeline()


@app.middleware("http")
async def guard(request: Request, call_next):
    """De fora do PC (TV, celulares): só ver a biblioteca, buscar, adicionar e tocar na TV."""
    path = request.url.path
    if not access.same_origin(request):
        return JSONResponse({"detail": "Origem não permitida"}, status_code=403)
    local = access.is_local(request)
    request.state.local = local
    if not local and path in ("/", "/index.html"):
        return RedirectResponse("/tv.html")           # o endereço "puro" aberto na TV
    if access.allowed(path, request.method, local):
        response = await call_next(request)
        if not path.startswith("/api/"):
            # Páginas, JS e CSS: o navegador sempre confere se mudou (resposta 304 se não). Sem
            # isso a TV ficava com tv.css/tv.js antigos depois de uma atualização do app.
            response.headers["Cache-Control"] = "no-cache"
        return response
    return JSONResponse({"detail": "Isso só pode ser feito no PC do karaokê"}, status_code=403)


REMOTE_PENDING = 8


class AddSong(BaseModel):
    url: str
    # metadados vindos da busca "word sync" (evitam reconsultar o YouTube e fixam a letra)
    title: str | None = None
    artist: str | None = None
    track: str | None = None
    channel: str | None = None
    duration: float | None = None
    lyrics_id: int | None = None


def _song(song_id: str) -> dict:
    # O id vira nome de pasta: só aceita o formato de id do YouTube (nada de "..", barras etc.).
    meta = pipeline.load(song_id) if youtube.video_id(song_id) == song_id else None
    if not meta:
        raise HTTPException(404, "Música não encontrada")
    return meta


@app.get("/api/search")
async def search(q: str = Query(min_length=1), mode: str = "all"):
    """mode=synced: só músicas com letra sincronizada + áudio de duração compatível.
    mode=all: busca ampla no YouTube (sem garantia de word sync)."""
    try:
        fn = youtube.search_synced if mode == "synced" else youtube.search
        return await run_in_threadpool(fn, q)
    except youtube.BotCheck as e:
        raise HTTPException(503, str(e))


class SettingsIn(BaseModel):
    separation: str | None = None
    mvsep_key: str | None = None      # None = não altera; "" = apaga
    mvsep_premium: bool | None = None


@app.get("/api/settings")
def get_settings():
    return settings.public()


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    if body.separation and body.separation not in settings.METHODS:
        raise HTTPException(400, "Método inválido")
    settings.save(body.model_dump())
    return settings.public()


@app.get("/api/preview/{vid}")
async def preview(vid: str):
    """Redireciona para o áudio do vídeo (prévia na busca; funciona mesmo com incorporação bloqueada).
    Só no PC: o link do YouTube é preso ao IP daqui e cada consulta conta para o anti-robô deles."""
    if not youtube.video_id(vid):
        raise HTTPException(400)
    try:
        url = await run_in_threadpool(youtube.audio_url, vid)
    except Exception as e:
        raise HTTPException(503, str(e))
    return RedirectResponse(url)


@app.get("/api/clip/{vid}")
async def clip(vid: str, request: Request):
    """Prévia no celular: os primeiros segundos, repassados por este PC."""
    if not re.fullmatch(r"[\w-]{11}", vid):
        raise HTTPException(400)
    try:
        data = await run_in_threadpool(youtube.clip, vid)
    except Exception as e:
        raise HTTPException(503, str(e))
    kind = "audio/webm" if data[:4] == b"\x1a\x45\xdf\xa3" else "audio/mp4"
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    m = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", ""))     # o iPhone exige Range
    if not m:
        return Response(data, media_type=kind, headers=headers)
    a, b = int(m[1]), min(int(m[2] or len(data)), len(data) - 1)
    if a > b:
        raise HTTPException(416, headers={"Content-Range": f"bytes */{len(data)}"})
    return Response(data[a:b + 1], 206, media_type=kind,
                    headers={**headers, "Content-Range": f"bytes {a}-{b}/{len(data)}"})


@app.get("/api/songs")
def songs():
    eta = jobs.queue_info()
    return [{**m, "progress": jobs.progress.get(m["id"]), **eta.get(m["id"], {})} for m in pipeline.list_songs()]


@app.post("/api/songs")
def add_song(body: AddSong, request: Request):
    if not request.state.local:      # cada música nova gasta MVSEP/GPU: de fora do PC, até 8 pendentes
        busy = sum(1 for m in pipeline.list_songs() if m["status"] in pipeline.ACTIVE)
        if busy >= REMOTE_PENDING:
            raise HTTPException(429, f"Já há {busy} músicas sendo preparadas. Espere alguma ficar pronta.")
    try:
        return jobs.add(body.url, body.model_dump(exclude={"url"}, exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/songs/{song_id}")
def get_song(song_id: str):
    return _song(song_id)


@app.post("/api/songs/{song_id}/retry")
def retry(song_id: str):
    _song(song_id)
    return jobs.retry(song_id)


@app.post("/api/songs/{song_id}/local")
def use_local(song_id: str):
    """Depois de uma falha do MVSEP: separar nesta máquina (só por escolha do usuário)."""
    _song(song_id)
    return jobs.use_local(song_id)


@app.post("/api/songs/{song_id}/cancel")
def cancel(song_id: str):
    _song(song_id)
    return jobs.cancel(song_id)


@app.delete("/api/songs/{song_id}")
def delete(song_id: str):
    """Exclui (cancelando antes, se estiver na fila ou processando)."""
    _song(song_id)
    jobs.delete(song_id)
    return {"ok": True}


@app.get("/api/songs/{song_id}/lyrics", response_class=PlainTextResponse)
def get_lyrics(song_id: str):
    _song(song_id)
    f = pipeline.song_dir(song_id) / "lyrics.lrc"
    return f.read_text(encoding="utf-8") if f.exists() else ""


@app.put("/api/songs/{song_id}/lyrics")
def put_lyrics(song_id: str, lrc: str = Body(media_type="text/plain")):
    """Aceita .lrc (com tempos de linha) ou texto puro (uma linha por verso) e realinha."""
    _song(song_id)
    if not lrc.strip():
        raise HTTPException(400, "Letra vazia")
    return jobs.set_lyrics(song_id, lrc, "manual")


@app.get("/api/lyrics/search")
async def lyrics_search(q: str = Query(min_length=1), duration: float | None = None):
    """Opções para a tela "Escolha a letra" (sincronizadas primeiro, depois as de duração mais próxima)."""
    try:
        items = await run_in_threadpool(lyrics.lrclib_search_all, q)
    except Exception as e:
        raise HTTPException(503, f"LRCLIB indisponível: {e}")
    for it in items:
        it["diff"] = round(abs(it["duration"] - duration), 1) if duration and it["duration"] else None
    items.sort(key=lambda it: (not it["synced"], it["diff"] if it["diff"] is not None else 999))
    return items


class ChooseLyrics(BaseModel):
    lyrics_id: int


@app.post("/api/songs/{song_id}/lyrics/choose")
async def choose_lyrics(song_id: str, body: ChooseLyrics):
    _song(song_id)
    try:
        text, synced = await run_in_threadpool(lyrics.lrclib_text, body.lyrics_id)
    except Exception as e:
        raise HTTPException(502, f"Não consegui baixar essa letra: {e}")
    return jobs.set_lyrics(song_id, text, "lrclib" if synced else "lrclib (sem tempo, alinhada)",
                           lyrics_quality=None)       # a nota era da transcrição antiga


@app.post("/api/songs/{song_id}/lyrics/accept")
def accept_lyrics(song_id: str):
    _song(song_id)
    return jobs.accept_lyrics(song_id)


@app.post("/api/songs/{song_id}/transcribe")
def transcribe(song_id: str):
    _song(song_id)
    return jobs.transcribe(song_id)


@app.get("/api/covers")
async def cover_search(q: str = Query(min_length=1)):
    try:
        return await run_in_threadpool(covers.search, q)
    except Exception as e:
        raise HTTPException(503, f"Busca de capas indisponível: {e}")


class CoverIn(BaseModel):
    url: str


@app.put("/api/songs/{song_id}/cover")
def set_cover(song_id: str, body: CoverIn):
    if not body.url.startswith("https://"):
        raise HTTPException(400, "URL de capa inválida")
    _song(song_id)
    meta = jobs.update(song_id, cover=body.url)
    bus.publish({"type": "status", "id": song_id, "status": meta["status"]})
    return meta


class InfoIn(BaseModel):
    title: str
    artist: str = ""


@app.put("/api/songs/{song_id}/info")
def set_info(song_id: str, body: InfoIn):
    """Corrige o nome e o artista da música (só no PC: de fora, o guard recusa qualquer PUT)."""
    old = _song(song_id)
    title, artist = body.title.strip()[:200], body.artist.strip()[:200]
    if not title:
        raise HTTPException(400, "O nome não pode ficar vazio")
    fields = {"title": title, "artist": artist, "names_edited": True}   # o pipeline não mexe mais
    if title != old.get("title"):
        fields["track"] = ""      # o nome antigo da faixa não vale mais nas buscas de letra/capa
    meta = jobs.update(song_id, **fields)
    bus.publish({"type": "status", "id": song_id, "status": meta["status"]})
    return meta


class GenreIn(BaseModel):
    genre: str


@app.put("/api/songs/{song_id}/genre")
def set_genre(song_id: str, body: GenreIn):
    """Corrige o gênero (a aba em que a música aparece). Vazio = sem gênero."""
    _song(song_id)
    meta = jobs.update(song_id, genre=body.genre.strip()[:30])
    bus.publish({"type": "status", "id": song_id, "status": meta["status"]})
    return meta


@app.get("/api/songs/{song_id}/alignment")
def get_alignment(song_id: str):
    _song(song_id)
    f = pipeline.song_dir(song_id) / "lyrics.json"
    if not f.exists():
        raise HTTPException(404, "Sem alinhamento palavra-a-palavra")
    return FileResponse(f, media_type="application/json", headers={"Cache-Control": "no-cache"})


@app.post("/api/songs/{song_id}/realign")
def realign(song_id: str):
    _song(song_id)
    return jobs.realign(song_id)


@app.get("/api/events")
async def events(request: Request):
    """SSE: status do pipeline e cada linha alinhada assim que fica pronta."""
    q = bus.subscribe()

    async def stream():
        try:
            # "hello": o cliente sabe que o SSE chega de verdade; sem ele em poucos segundos
            # (túnel que segura a resposta), passa a usar /api/poll
            yield "retry: 2000\n\nevent: hello\ndata: {}\n\n"
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        finally:
            bus.unsubscribe(q)

    # Content-Type exatamente "text/event-stream" (sem "; charset=utf-8", que o Starlette acrescenta
    # sozinho): é por ele que o túnel do Cloudflare decide repassar cada evento na hora em vez de
    # segurar a resposta inteira — com o charset, a TV e os celulares não recebiam nada.
    return StreamingResponse(stream(), headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                                "X-Accel-Buffering": "no"})


@app.get("/api/poll")
async def poll(since: int = -1):
    """Mesmos eventos do SSE por consulta longa: responde assim que houver algo depois de `since`
    (ou em 20 s, vazio). `since=-1`: só informa o número atual, para começar a acompanhar."""
    if since < 0 or since > bus.seq:            # servidor reiniciou: recomeça do número atual
        return {"seq": bus.seq, "events": [], "reset": since >= 0}
    seq, events = bus.since(since)
    if not events:
        q = bus.subscribe()
        try:
            await asyncio.wait_for(q.get(), timeout=20)
            await asyncio.sleep(0.4)            # junta a rajada (progresso sai ~3x/s)
        except asyncio.TimeoutError:
            pass
        finally:
            bus.unsubscribe(q)
        seq, events = bus.since(since)
    return {"seq": seq, "events": events}


@app.get("/api/songs/{song_id}/pitch")
def get_pitch(song_id: str):
    _song(song_id)
    f = pipeline.song_dir(song_id) / "pitch.json"
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, media_type="application/json")


@app.get("/api/songs/{song_id}/stems/{stem}")
def get_stem(song_id: str, stem: str,
             semitones: int = Query(0, ge=-12, le=12),
             tempo: float = Query(1.0, ge=0.5, le=1.5)):
    if stem not in STEMS:
        raise HTTPException(404)
    _song(song_id)
    if not (pipeline.song_dir(song_id) / f"{stem}.wav").exists():  # permite tocar durante realinhamento
        raise HTTPException(409, "Stems ainda não separados")
    path = audio_fx.render(pipeline.song_dir(song_id), stem, semitones, round(tempo, 2))
    return FileResponse(path)


@app.get("/api/songs/{song_id}/mix")
async def get_mix(song_id: str, name: str = "karaoke"):
    """Áudio leve (1 arquivo AAC) para TV e celular. Renderiza na 1ª vez (~4 s) e guarda."""
    if name not in audio_fx.MIXES:
        raise HTTPException(404)
    _song(song_id)
    d = pipeline.song_dir(song_id)
    if not all((d / f"{s}.wav").exists() for s in STEMS):
        raise HTTPException(409, "Stems ainda não separados")
    path = await run_in_threadpool(audio_fx.mix, d, name)
    return FileResponse(path, media_type="audio/mp4")


# ------------------------------------------------------------------ TV e celulares
def _lan_ip() -> str | None:
    """IP deste PC na rede local (None sem rede)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.0.1", 9))              # não envia nada: só escolhe a interface
            return s.getsockname()[0]
    except OSError:
        return None


def _base_url(request: Request) -> str:
    """Endereço que os celulares usam: o do túnel; senão o IP da rede local; senão o da requisição."""
    if tunnel.public_url:
        return tunnel.public_url
    host = request.headers.get("host", "")
    if host.split(":")[0] in ("127.0.0.1", "localhost") and HOST == "0.0.0.0" and (ip := _lan_ip()):
        return f"http://{ip}:{PORT}"
    return f"{'https' if access.is_https(request) else 'http'}://{host}"


@app.get("/api/qr.svg")
def qr(request: Request):
    """QR code que leva o celular à página de escolher/adicionar músicas."""
    import io

    import segno
    buf = io.BytesIO()      # arquivo SVG completo (com xmlns): o svg_inline não abre em <img>
    segno.make(f"{_base_url(request)}/celular.html", error="m").save(
        buf, kind="svg", scale=8, dark="#000", light="#fff", border=2)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


# O que a TV está tocando (só em memória): os celulares mostram e perguntam antes de trocar.
tv_state: dict = {"song_id": None, "playing": False, "mix": "guide", "at": 0.0}
tv_next: list[str] = []      # "tocar depois": ids na ordem em que foram pedidos (só em memória)
TV_NEXT_MAX = 30
TV_COMMANDS = {"open", "play", "pause", "toggle", "stop", "skip", "restart", "seek", "delay", "mix"}


@app.get("/api/tv")
def get_tv(request: Request):
    return {**tv_state, "next": list(tv_next), "url": _base_url(request), "tunnel": tunnel.status,
            "lan": f"http://{ip}:{PORT}" if HOST == "0.0.0.0" and (ip := _lan_ip()) else None,
            "alive": time.time() - tv_state["at"] < 45}


class NextIn(BaseModel):
    song_id: str


@app.post("/api/tv/next")
def tv_next_add(body: NextIn):
    """Celular: "tocar depois". Entra no fim da lista do que vem a seguir."""
    meta = _song(body.song_id)
    if meta["status"] != "ready":
        raise HTTPException(409, "Essa música ainda não está pronta")
    if body.song_id not in tv_next and len(tv_next) < TV_NEXT_MAX:
        tv_next.append(body.song_id)
        bus.publish({"type": "tv", "next": list(tv_next)})
    return {"next": list(tv_next)}


@app.post("/api/tv/next/remove")
def tv_next_remove(body: NextIn):
    if body.song_id in tv_next:
        tv_next.remove(body.song_id)
        bus.publish({"type": "tv", "next": list(tv_next)})
    return {"next": list(tv_next)}


@app.post("/api/tv/next/take")
def tv_next_take():
    """A TV terminou uma música: pega a próxima da lista (pulando as que foram excluídas)."""
    while tv_next:
        sid = tv_next.pop(0)
        meta = pipeline.load(sid)
        if meta and meta["status"] == "ready":
            bus.publish({"type": "tv", "next": list(tv_next)})
            return {"song_id": sid}
    return {"song_id": None}


class TvState(BaseModel):
    song_id: str | None = None
    playing: bool = False
    mix: str = "karaoke"


@app.post("/api/tv/state")
def set_tv(body: TvState):
    """A TV avisa o que está tocando (e dá sinal de vida a cada 20 s)."""
    mix = body.mix if body.mix in audio_fx.MIXES else "karaoke"
    changed = (tv_state["song_id"], tv_state["playing"], tv_state["mix"]) != (body.song_id, body.playing, mix)
    tv_state.update(song_id=body.song_id, playing=body.playing, mix=mix, at=time.time())
    if changed:
        bus.publish({"type": "tv", "song_id": body.song_id, "playing": body.playing})
    return {"ok": True}


class CommandIn(BaseModel):
    cmd: str
    value: float | str | None = None


@app.post("/api/tv/command")
def tv_command(body: CommandIn):
    """Controle remoto (celular → TV), entregue pelo canal de eventos. `open` = tocar a música."""
    if body.cmd not in TV_COMMANDS:
        raise HTTPException(400, "Comando desconhecido")
    if body.cmd == "open":
        meta = _song(str(body.value))
        if meta["status"] != "ready":
            raise HTTPException(409, "Essa música ainda não está pronta")
    bus.publish({"type": "tv_cmd", "cmd": body.cmd, "value": body.value})
    return {"ok": True}


app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

if __name__ == "__main__":
    import sys

    import uvicorn

    if "--festa" in sys.argv or "--party" in sys.argv:
        tunnel.start(PORT)
        if HOST == "0.0.0.0" and (ip := _lan_ip()):
            print(f"\n[rede] TV no mesmo Wi-Fi: http://{ip}:{PORT}\n", flush=True)
    uvicorn.run(app, host=HOST, port=PORT)
