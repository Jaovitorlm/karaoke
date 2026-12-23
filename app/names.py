"""Nome e artista no formato da biblioteca: título = só o nome da música, artista = só o artista.

O YouTube entrega "Pink Floyd – Time (Official Audio)" com o artista no canal; aqui isso vira
título "Time" e artista "Pink Floyd", como se o usuário tivesse corrigido à mão em "Editar".
"""
import re
import unicodedata

# Avisos do upload que não fazem parte do nome. "Ao vivo", "Acústico" etc. ficam: dizem qual versão é.
_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*\b(official|oficial|video|vídeo|audio|áudio|lyrics?|letra|clipe|videoclipe|hd|4k|"
    r"remaster(ed|izado|izada)?|visuali[sz]er|mv|legendado)\b[^\)\]]*[\)\]]", re.I)
_DASH = re.compile(r"\s+[-–—]\s+")
_CHANNEL = re.compile(r"\s*(-\s*topic|oficial|official|vevo)\s*$", re.I)


def _key(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").casefold())
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not unicodedata.combining(c)))


def _same(a: str, b: str) -> bool:
    """O mesmo artista? "Fred e Fabrício" = "Fred & Fabrício"."""
    a, b = (_key(re.sub(r"\s+(e|and)\s+", " & ", x or "", flags=re.I)) for x in (a, b))
    return bool(a) and a == b


def _case(s: str) -> str:
    """TUDO MAIÚSCULO (com mais de uma palavra) ou tudo minúsculo → Iniciais Maiúsculas."""
    if s.islower() or (s.isupper() and " " in s):
        return " ".join(w.capitalize() for w in s.split())
    return s


def clean(meta: dict) -> dict:
    """{"title", "artist"} limpos a partir do que o YouTube informou (title, track, artist, channel)."""
    artist = (meta.get("artist") or "").strip()
    raw = unicodedata.normalize("NFKC", meta.get("track") or meta.get("title") or "")
    title = re.sub(r"\s+", " ", _NOISE.sub("", raw)).strip(" -–—|")
    channel = _CHANNEL.sub("", meta.get("channel") or "").strip()
    parts = _DASH.split(title, maxsplit=1)
    if len(parts) == 2:
        left, right = (p.strip() for p in parts)
        if not artist and _same(right, channel):         # "Música - Artista", no canal dele
            artist, title = right, left
        elif not artist:                                 # "Artista - Música"
            artist, title = left, right
        elif _same(left, artist):                 # o artista repetido na frente
            title = right
        elif _same(right, artist):                # "Música - Artista"
            title = left
    if not artist:
        artist = channel
    return {"title": _case(title) or meta.get("title") or "", "artist": artist}
