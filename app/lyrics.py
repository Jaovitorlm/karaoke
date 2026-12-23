"""Obtém letra sincronizada (.lrc): busca no LRCLIB; sem letra lá, transcreve com o Whisper."""
import difflib
import re
import unicodedata
from pathlib import Path

from .config import WHISPER_MODEL
from .net import get_json

LRCLIB = "https://lrclib.net/api"

_NOISE = re.compile(
    r"[\(\[][^\)\]]*(official|oficial|video|vídeo|audio|áudio|lyric|letra|clipe|hd|4k|remaster|"
    r"visualizer|ao vivo|live|mv)[^\)\]]*[\)\]]",
    re.I,
)


def _clean(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")  # converte ＴＥＸＴＯ　ＬＡＲＧＯ em texto normal
    s = _NOISE.sub("", s)
    s = re.sub(r"[\(\[]\s*(19|20)\d{2}\s*[\)\]]", "", s)
    return re.sub(r"\s+", " ", s).strip(" -|")


def guess_artist_track(meta: dict) -> tuple[str | None, str]:
    artist = (meta.get("artist") or "").split(",")[0].strip()
    if artist and meta.get("track"):
        return artist, meta["track"]
    title = _clean(meta.get("title") or "")
    if artist:                        # artista conhecido: o título é só o nome da música (names.clean)
        return artist, title
    if " - " in title:
        artist, track = title.split(" - ", 1)
        return artist.strip(), track.strip()
    channel = meta.get("channel") or ""
    if channel.endswith(" - Topic"):  # canais automáticos "Artista - Topic"
        return channel[: -len(" - Topic")], title
    return None, title


def lrclib_search(params: dict) -> list[dict]:
    """Letras SINCRONIZADAS do LRCLIB: [{artist, track, duration, lrc}]."""
    return [{"id": x.get("id"), "artist": x.get("artistName"), "track": x.get("trackName"),
             "duration": float(x.get("duration") or 0), "lrc": x["syncedLyrics"]}
            for x in get_json(f"{LRCLIB}/search", params) if x.get("syncedLyrics") and x.get("duration")]


def _preview(text: str, n: int = 2) -> str:
    lines = [re.sub(r"\[[^\]]*\]", "", l).strip() for l in (text or "").splitlines()]
    return " / ".join([l for l in lines if l][:n])


def lrclib_search_all(query: str) -> list[dict]:
    """Para a tela "Escolha a letra": sincronizadas E sem tempo (o alinhador sincroniza texto puro)."""
    out = []
    for x in get_json(f"{LRCLIB}/search", {"q": query}):
        if x.get("instrumental") or not (x.get("syncedLyrics") or x.get("plainLyrics")):
            continue
        out.append({"id": x["id"], "artist": x.get("artistName"), "track": x.get("trackName"),
                    "album": x.get("albumName"), "duration": float(x.get("duration") or 0),
                    "synced": bool(x.get("syncedLyrics")),
                    "preview": _preview(x.get("syncedLyrics") or x.get("plainLyrics"))})
    return out


def lrclib_text(lyrics_id: int) -> tuple[str, bool]:
    """Texto de uma letra do LRCLIB pelo id: a sincronizada se houver, senão a sem tempo.
    Devolve (texto, sincronizada?)."""
    x = get_json(f"{LRCLIB}/get/{int(lyrics_id)}")
    if x.get("syncedLyrics"):
        return x["syncedLyrics"], True
    if x.get("plainLyrics"):
        return x["plainLyrics"], False
    raise ValueError("Essa letra não tem texto.")


def _same(a: str | None, b: str | None) -> bool:
    na, nb = (re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower())
              for x in (a, b))
    return bool(na and nb) and (na in nb or nb in na)


def auto_lrc(meta: dict, tol: float) -> tuple[str, str] | None:
    """Letra automática, em ordem de confiança. Devolve (texto, fonte) ou None:
      1) LRCLIB sincronizada com a duração do áudio (± tol)
      2) LRCLIB sem tempo, mesmo artista e música, duração compatível — o alinhador sincroniza
    (a 3ª opção, transcrever com o Whisper, fica com o pipeline)."""
    try:
        if meta.get("lyrics_id"):         # letra já casada com o vídeo na busca "word sync"
            text, synced = lrclib_text(meta["lyrics_id"])
            return (text, "lrclib") if synced else None
        artist, track = guess_artist_track(meta)
        dur = meta.get("duration")
        cands = lrclib_search({"track_name": track, "artist_name": artist} if artist else {"q": track})
        if not cands and artist:          # artista escrito diferente na base ("A & B" x "A e B")
            cands = lrclib_search({"q": f"{artist} {track}"})
        if cands and dur:
            best = min(cands, key=lambda c: abs(c["duration"] - dur))
            if abs(best["duration"] - dur) <= tol:
                return best["lrc"], "lrclib"
        for c in lrclib_search_all(f"{artist or ''} {track}".strip()):
            if c["synced"] or not _same(c["track"], track) or (artist and not _same(c["artist"], artist)):
                continue
            if dur and c["duration"] and abs(c["duration"] - dur) > max(tol, 8):
                continue
            text, _ = lrclib_text(c["id"])
            return text, "lrclib (sem tempo, alinhada)"
    except Exception as e:                # LRCLIB fora do ar: segue para a transcrição, mas avisa
        print(f"[letra] busca no LRCLIB falhou ({type(e).__name__}: {e}); vai transcrever com o Whisper")
    return None


def plain(text: str) -> str:
    """A letra sem os tempos, um verso por linha."""
    return "\n".join(l for l in (re.sub(r"\[[^\]]*\]", "", x).strip() for x in text.splitlines()) if l)


def _tokens(text: str) -> list[str]:
    s = unicodedata.normalize("NFKD", plain(text).lower())
    return re.sub(r"[^a-z0-9'\s]", "", "".join(c for c in s if not unicodedata.combining(c))).split()


def heard_fit(text: str, heard: list[str]) -> float:
    """0 a 1: o quanto a letra bate, NA ORDEM, com as palavras ouvidas na gravação."""
    words = _tokens(text)
    if not words or not heard:
        return 0.0
    blocks = difflib.SequenceMatcher(None, words, heard, autojunk=False).get_matching_blocks()
    return 2 * sum(b.size for b in blocks) / (len(words) + len(heard))


def alternatives(meta: dict, current: str, heard: list[str], n: int = 2) -> list[str]:
    """Letras do LRCLIB (mesmo artista e música, qualquer duração) que batem com o que é cantado
    pelo menos tão bem quanto a atual, da melhor para a pior e sem os tempos. A duração cadastrada
    lá engana: a mesma letra aparece com várias, copiada de uma edição para outra."""
    artist, track = guess_artist_track(meta)
    texts = {" ".join(_tokens(current)): plain(current)}
    for x in get_json(f"{LRCLIB}/search", {"q": f"{artist or ''} {track}".strip()}):
        if _same(x.get("trackName"), track) and (not artist or _same(x.get("artistName"), artist)):
            t = plain(x.get("syncedLyrics") or x.get("plainLyrics") or "")
            if t:
                texts.setdefault(" ".join(_tokens(t)), t)
    base = heard_fit(current, heard)
    ranked = sorted(((heard_fit(t, heard), t) for t in texts.values()), key=lambda p: -p[0])
    return [t for f, t in ranked if f >= base][:n]


def _ts(t: float) -> str:
    m, s = divmod(max(t, 0.0), 60)
    return f"[{int(m):02d}:{s:05.2f}]"


def transcribe_lrc(vocals: Path, on_progress=None, with_quality: bool = False):
    """Transcreve a voz isolada em .lrc (uma linha por trecho cantado).
    on_progress(frac) acompanha pelo tempo da música já transcrito.
    with_quality=True devolve (texto, qualidade) — ver _quality."""
    from faster_whisper import WhisperModel

    import librosa
    import numpy as np

    # Carrega com librosa e passa o array: o decodificador interno do faster-whisper (PyAV)
    # quebra com PyAV >= 15 ("unexpected keyword argument 'metadata_errors'").
    audio, _ = librosa.load(vocals, sr=16000, mono=True)
    total = max(1.0, len(audio) / 16000)

    # Sem o filtro de silêncio o Whisper inventa texto onde não há voz ("Thank you.", "Obrigado."
    # em intros e solos). Na faixa de voz isolada esses trechos são mudos: verso sem som não entra.
    rms = librosa.feature.rms(y=audio, frame_length=640, hop_length=320, center=False)[0]   # 50 quadros/s
    sounding = rms[rms > 1e-4]
    floor = 0.03 * float(np.percentile(sounding, 95)) if len(sounding) else 1.0

    def silent(start: float, end: float) -> bool:
        r = rms[int(start * 50):max(int(start * 50) + 1, int(end * 50))]
        return not len(r) or float((r > floor).mean()) < 0.15

    def run(device: str, compute: str):
        model = WhisperModel(WHISPER_MODEL, device=device, compute_type=compute)
        # condition_on_previous_text=False: com o contexto ligado o Whisper "trava" no refrão no fim
        # da música (repete o mesmo verso e pula os seguintes — medido: 40 s de letra perdidos).
        # vad_filter=False: o filtro de silêncio cortava versos curtos e esticados ("Amor, amor").
        segments, _ = model.transcribe(audio, vad_filter=False, word_timestamps=True, beam_size=5,
                                       condition_on_previous_text=False)
        lines, probs, prev = [], [], ""
        for s in segments:                         # gerador: transcreve conforme itera
            if on_progress:
                on_progress(min(1.0, s.end / total))
            text = s.text.strip()
            n = len(text.split())
            # O Whisper às vezes "gagueja": repete o verso anterior (ou inventa um) espremido em
            # milissegundos. Cantado de verdade leva tempo: fora disso, não é um verso.
            same = text.lower() == prev.lower()
            if not text or (n >= 2 and s.end - s.start < (0.25 if same else 0.1) * n):
                continue
            if silent(s.start, s.end):
                continue
            prev = text
            lines.append(f"{_ts(s.start)}{text}")
            probs += [w.probability for w in (s.words or [])]
        return "\n".join(lines), probs

    try:
        text, probs = run("cuda", "float16")
    except Exception as e:  # sem CUDA/cuBLAS para o ctranslate2 → CPU (bem mais lento: fica registrado)
        print(f"[whisper] falhou na GPU ({type(e).__name__}: {e}); transcrevendo na CPU")
        text, probs = run("cpu", "int8")
    return (text, _quality(probs)) if with_quality else text


def _quality(probs: list[float]) -> dict:
    """Confiança do Whisper nas palavras. Abaixo do limite a letra provavelmente tem erros e o
    app avisa para revisar (ou usar uma letra de outra fonte)."""
    if not probs:
        return {"score": 0, "ok": False, "label": "Nada reconhecido"}
    probs = [float(p) for p in probs]          # tipos do NumPy não vão para o song.json
    mean = sum(probs) / len(probs)
    low = sum(p < 0.4 for p in probs) / len(probs)
    score = round(100 * mean)
    ok = mean >= 0.6 and low <= 0.25
    return {"score": score, "low_words_pct": round(100 * low), "words": len(probs), "ok": ok,
            "label": "Boa" if ok else "Revisar: o Whisper ficou em dúvida em várias palavras"}
