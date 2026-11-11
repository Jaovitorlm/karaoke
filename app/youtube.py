"""Busca (priorizando áudio oficial / Topic) e download de áudio do YouTube via yt-dlp."""
import re
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yt_dlp

from . import lyrics
from .config import COOKIES_BROWSER, COOKIES_FILE, DURATION_TOL, MAX_SECONDS

_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([\w-]{11})")
_AUTH = {}
if COOKIES_FILE:
    _AUTH["cookiefile"] = COOKIES_FILE
elif COOKIES_BROWSER:
    _AUTH["cookiesfrombrowser"] = (COOKIES_BROWSER,)
_BASE = {"quiet": True, "no_warnings": True, "skip_download": True, **_AUTH}
_probe_cache: dict[str, dict] = {}   # evita reconsultar o mesmo vídeo (o YouTube bloqueia excesso)


class BotCheck(RuntimeError):
    pass


class TooLong(ValueError):
    pass


def too_long(info: dict) -> str | None:
    """Motivo para não baixar este vídeo (longo demais ou ao vivo), ou None se pode."""
    if info.get("is_live") or info.get("live_status") == "is_live":
        return "Transmissões ao vivo não podem ser adicionadas."
    dur = info.get("duration") or 0
    if dur > MAX_SECONDS:
        return (f"Esse vídeo tem {dur / 60:.0f} min; o limite é {MAX_SECONDS / 60:.0f} min "
                "(mude em KARAOKE_MAX_MINUTES).")
    return None


def _artist(info: dict) -> str | None:
    """O 1º artista. O campo `artist` do YouTube junta todos com vírgula ("A & B, Convidado")."""
    artists = info.get("artists") or []
    return (artists[0] if artists else None) or info.get("artist") or info.get("creator")


def _friendly(e: Exception) -> Exception:
    if "not a bot" in str(e) or "Sign in to confirm" in str(e):
        return BotCheck(
            "O YouTube pediu verificação anti-robô (excesso de requisições deste IP). Espere alguns "
            "minutos ou configure cookies: KARAOKE_COOKIES_BROWSER=firefox ou KARAOKE_COOKIES_FILE=cookies.txt")
    return e

# Classificação pelo título/canal. Ordem importa: o primeiro padrão que casar define o tipo.
KINDS = [
    ("other_version", r"karaok|cover|instrumental|remix|sped ?up|slowed|nightcore|\b8d\b|reac(t|ç)|"
                      r"tutorial|aula|como tocar|piano version|guitar|playback|backing track|mashup|medley"),
    ("live", r"\bao vivo\b|\blive\b|\bacústico\b|\bacustico\b|\bacoustic\b|\bmtv\b|\bshow\b|\bconcert"),
    ("video", r"official (music )?video|clipe|videoclipe|\bmv\b|music video|vídeo oficial|video oficial"),
    ("official_audio", r"(official|oficial) audio|áudio oficial|audio oficial|\(audio\)|\[audio\]|"
                       r"official visuali[sz]er|visuali[sz]er"),
    ("lyric_video", r"lyric|letra|legendado|tradução|traducao"),
]
KIND_SCORE = {"track": 60, "official_audio": 45, "lyric_video": 20, "unknown": 10,
              "live": -40, "video": -50, "other_version": -80}
HIDDEN_KINDS = {"video", "live", "other_version"}


def video_id(url: str) -> str | None:
    if re.fullmatch(r"[\w-]{11}", url):
        return url
    m = _ID_RE.search(url)
    return m.group(1) if m else None


def relevance(r: dict, query: str) -> float:
    """Fração das palavras da busca presentes no título/canal/artista (0..1)."""
    q = {w for w in _norm(query).split() if len(w) > 1}
    text = set(_norm(f"{r.get('title')} {r.get('channel')} {r.get('artist')}").split())
    return len(q & text) / len(q) if q else 1.0


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    # \w e não [a-z0-9]: títulos em outros alfabetos viravam "" e casavam com qualquer coisa.
    # Espaços colapsados: "Guns N' Roses" e "Guns N Roses" têm de dar o mesmo texto.
    return re.sub(r"[\W_]+", " ", s).strip()


def classify(r: dict, query: str) -> str:
    if r.get("from_music") or (r.get("channel") or "").endswith(" - Topic"):
        kind = "track"   # faixa de áudio do YouTube Music / canal "Artista - Topic"
    else:
        kind = "unknown"
    text = unicodedata.normalize("NFKC", r.get("title") or "")   # ＬＯＦＩ → LOFI
    for k, pat in KINDS:
        if re.search(pat, text, re.I):
            # O usuário pediu explicitamente ("ao vivo", "remix"...)? Então não penaliza.
            if re.search(pat, query, re.I):
                continue
            if kind == "track" and k in ("official_audio", "lyric_video"):
                continue
            kind = k
            break
    return kind


# ----------------------------------------------------------------------------- fontes
def _yt_search(query: str, limit: int) -> list[dict]:
    with yt_dlp.YoutubeDL({**_BASE, "extract_flat": True}) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    return [{"id": e["id"], "title": e.get("title"), "channel": e.get("channel") or e.get("uploader"),
             "duration": e.get("duration")} for e in info.get("entries") or [] if e and e.get("id")]


def probe(url_or_id: str) -> dict:
    """Metadados sem baixar (título, artista, faixa, duração, canal)."""
    vid = video_id(url_or_id) or url_or_id
    if vid in _probe_cache:
        return dict(_probe_cache[vid])
    try:
        with yt_dlp.YoutubeDL(_BASE) as ydl:
            e = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
    except Exception as err:
        raise _friendly(err) from err
    _probe_cache[vid] = info = {
        "id": vid,
        "title": e.get("title"),
        "artist": _artist(e),
        "track": e.get("track"),
        "channel": e.get("channel") or e.get("uploader"),
        "duration": e.get("duration"),
        "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
    }
    return dict(info)


_audio_cache: dict[str, tuple[float, str]] = {}


_BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/130.0 Safari/537.36", "Range": "bytes=0-"}


def _plays_now(url: str) -> bool:
    """O link responde a um pedido como o do <audio> do navegador?"""
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_BROWSER), timeout=10) as r:
            return r.status in (200, 206)
    except Exception:
        return False


def audio_url(vid: str) -> str:
    """Link direto do áudio (para prévia). O link do googlevideo vale ~6 h e é preso ao IP,
    que é o mesmo do navegador por ser tudo local.

    O YouTube entrega vários links de áudio para o mesmo vídeo, e os de melhor qualidade são
    recusados (403) nos primeiros segundos — é o tempo do anúncio, que o download espera e a
    prévia não pode. Por isso testa do melhor para o pior e devolve o primeiro que toca agora."""
    import time
    hit = _audio_cache.get(vid)
    if hit and time.time() - hit[0] < 3 * 3600:
        return hit[1]
    try:
        with yt_dlp.YoutubeDL(_BASE) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
    except Exception as err:
        raise _friendly(err) from err
    audio = [f for f in info.get("formats") or [] if f.get("url") and f.get("protocol") == "https"
             and f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
    audio.sort(key=lambda f: (f.get("ext") == "m4a", f.get("abr") or 0), reverse=True)   # m4a toca em tudo
    for f in audio:
        if _plays_now(f["url"]):
            _audio_cache[vid] = (time.time(), f["url"])
            return f["url"]
    raise RuntimeError("O YouTube não liberou nenhum link de áudio para a prévia.")


def _music_search(query: str, limit: int) -> list[dict]:
    """Aba 'Músicas' do YouTube Music: só faixas de áudio (as versões 'Topic')."""
    url = "https://music.youtube.com/search?q=" + urllib.parse.quote(query) + "#songs"
    with yt_dlp.YoutubeDL({**_BASE, "extract_flat": True, "playlistend": limit}) as ydl:
        info = ydl.extract_info(url, download=False)
    ids = [e["id"] for e in (info.get("entries") or [])[:limit] if e and e.get("id")]
    with ThreadPoolExecutor(3) as ex:     # a listagem não traz duração/artista (3 por vez, com cache)
        items = list(ex.map(lambda i: _safe(probe, i), ids))
    return [dict(x, from_music=True) for x in items if x]


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


# ----------------------------------------------------------------------------- busca "word sync garantido"
def search_synced(query: str, max_songs: int = 6, per_song: int = 8) -> dict:
    """Parte da base de letras: só devolve músicas que têm letra SINCRONIZADA no LRCLIB e um
    áudio no YouTube com título certo e duração compatível (± DURATION_TOL) com essa letra.
    Usa só listagens de busca do YouTube (não abre a página de cada vídeo → menos bloqueio)."""
    # Variações: o LRCLIB não acha "fred e fabricio" se o artista é "Fred & Fabrício".
    variants = [query, re.sub(r"\s+(e|&|and|feat\.?|ft\.?)\s+", " ", query, flags=re.I)]
    words = query.split()
    if len(words) > 3:
        variants.append(" ".join(words[:3]))
    cands = []
    for q in dict.fromkeys(variants):
        cands = lyrics.lrclib_search({"q": q})
        if cands:
            break
    groups: dict[tuple, dict] = {}
    for c in cands:
        key = (_norm(c["artist"]), _norm(c["track"]))
        g = groups.setdefault(key, {"artist": c["artist"], "track": c["track"], "versions": []})
        g["versions"].append({"id": c["id"], "duration": c["duration"]})
    # Popularidade: posição do artista+música na busca geral do YouTube (o LRCLIB não ordena por isso).
    with ThreadPoolExecutor(4) as ex:
        general = ex.submit(_safe, _yt_search, query, 20)
        general = general.result() or []

    def popularity(g: dict) -> int:
        a, t = _norm(g["artist"]), _norm(g["track"])
        for rank, v in enumerate(general):
            text = _norm(f"{v.get('title')} {v.get('channel')}")
            if t in text and a in text:
                return rank
        return 999

    songs = sorted(groups.values(), key=popularity)[:max_songs]

    with ThreadPoolExecutor(4) as ex:
        lists = list(ex.map(lambda g: _safe(_yt_search, f"{g['artist']} {g['track']}", per_song), songs))
    if songs and all(v is None for v in lists):
        _yt_search(f"{songs[0]['artist']} {songs[0]['track']}", 1)   # repete para levantar o erro real

    results, unmatched = [], []
    for g, vids in zip(songs, lists):
        track, artist = _norm(g["track"]), _norm(g["artist"])
        best = None
        for v in vids or []:
            dur = v.get("duration")
            if not dur or track not in _norm(v.get("title")):
                continue
            ver = min(g["versions"], key=lambda x: abs(x["duration"] - dur))
            diff = abs(ver["duration"] - dur)
            if diff > DURATION_TOL:
                continue
            kind = classify(v, query)
            if kind in HIDDEN_KINDS:
                continue
            who = _norm(f"{v.get('title')} {v.get('channel')}")
            score = KIND_SCORE[kind] - diff * 5 + (30 if artist and artist in who else 0)
            if artist and artist in _norm(v.get("channel")):
                score += 35          # canal do próprio artista / "Artista - Topic" = áudio oficial
                if kind == "unknown":
                    kind = "artist_channel"
            if best is None or score > best["score"]:
                best = {**v, "kind": kind, "score": round(score, 1), "diff": round(diff, 1),
                        "lyrics_id": ver["id"], "lyrics_duration": ver["duration"],
                        "url": f"https://www.youtube.com/watch?v={v['id']}",
                        "thumbnail": f"https://i.ytimg.com/vi/{v['id']}/mqdefault.jpg"}
        if best:
            results.append({"artist": g["artist"], "track": g["track"], **best})
        else:
            unmatched.append({"artist": g["artist"], "track": g["track"]})
    return {"results": results, "unmatched": unmatched, "lyrics_songs": len(groups)}


# ----------------------------------------------------------------------------- busca ampla (sem garantia)
def search(query: str, limit: int = 12) -> dict:
    with ThreadPoolExecutor(3) as ex:
        f_music = ex.submit(_safe, _music_search, query, 4)
        f_yt = ex.submit(_yt_search, query, limit)
        f_lrc = ex.submit(_safe, lyrics.lrclib_search, {"q": query})
        music, lrc = f_music.result() or [], f_lrc.result() or []
        try:
            yt = f_yt.result()
        except Exception as err:
            if not music:
                raise _friendly(err) from err
            yt = []

    merged: dict[str, dict] = {}
    for rank, r in enumerate(music + yt):
        if r["id"] in merged:
            continue
        r["rank"] = rank
        merged[r["id"]] = r

    results = []
    for r in merged.values():
        r["kind"] = classify(r, query)
        rel = relevance(r, query)
        score = KIND_SCORE[r["kind"]] - r.pop("rank") * 1.5 + 50 * rel
        if rel < 0.6:          # ex.: outra música do mesmo artista vinda do YouTube Music
            score -= 60
        dur = r.get("duration") or 0
        if dur and not 60 <= dur <= 600:
            score -= 30
        # Bônus: existe letra sincronizada com essa duração e o título bate.
        title = _norm(r.get("title"))
        best = None
        for c in lrc:
            if _norm(c["track"]) and _norm(c["track"]) in title and dur:
                diff = abs(c["duration"] - dur)
                if diff <= DURATION_TOL and (best is None or diff < best["diff"]):
                    best = {"diff": round(diff, 1), "duration": c["duration"],
                            "artist": c["artist"], "track": c["track"]}
        if best:
            score += 40
        elif lrc:
            score -= 25        # a base conhece a música, mas nenhuma versão tem essa duração
        # Artista original (segundo a base de letras) aparece no título/canal? Separa original de cover.
        who = _norm(f"{r.get('title')} {r.get('channel')} {r.get('artist')}")
        artists = {_norm(c["artist"]) for c in lrc if c.get("artist")}
        if any(a and a in who for a in artists):
            score += 30
        r["lyrics_match"] = best
        r["score"] = round(score, 1)
        r["hidden"] = r["kind"] in HIDDEN_KINDS
        r["url"] = f"https://www.youtube.com/watch?v={r['id']}"
        r["thumbnail"] = f"https://i.ytimg.com/vi/{r['id']}/mqdefault.jpg"
        results.append(r)

    results.sort(key=lambda r: -r["score"])
    return {"results": results, "lyrics_candidates": len(lrc)}


def download(url: str, dest: Path, checkpoint=None, on_progress=None) -> dict:
    """Baixa o melhor áudio e converte para dest/original.wav (requer ffmpeg).
    `checkpoint()` é chamado a cada bloco baixado e pode levantar exceção para cancelar;
    `on_progress(frac)` recebe a fração baixada (0..1)."""
    dest.mkdir(parents=True, exist_ok=True)

    def hook(d: dict) -> None:
        if checkpoint:
            checkpoint()
        if on_progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                on_progress(0.9 * d.get("downloaded_bytes", 0) / total)   # 10% final = conversão p/ wav

    opts = {
        "progress_hooks": [hook],
        "format": "bestaudio/best",
        "outtmpl": str(dest / "original.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "match_filter": lambda info, *, incomplete=False: too_long(info),    # recusa antes de baixar
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
    }
    try:
        with yt_dlp.YoutubeDL({**opts, **_AUTH}) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as err:
        raise _friendly(err) from err
    why = "O YouTube não devolveu o vídeo." if not info else too_long(info)
    if why or not (dest / "original.wav").exists():
        raise TooLong(why or "O vídeo não foi baixado.")
    return {   # metadados vêm junto com o download (sem requisição extra ao YouTube)
        "title": info.get("title"),
        "artist": _artist(info),
        "track": info.get("track"),
        "channel": info.get("channel") or info.get("uploader"),
        "duration": info.get("duration"),
    }
