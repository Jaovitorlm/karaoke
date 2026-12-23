"""Capas de álbum pela busca pública do iTunes (gratuita, sem chave)."""
import re

import requests

from .genre import _words, query
from .net import get_json


def _title(s: str) -> set[str]:
    return _words(re.sub(r"[\(\[].*?[\)\]]|\|.*$", "", s or ""))


def youtube_ok(meta: dict) -> bool:
    """A foto do YouTube serve? Só se existir em tamanho grande (sem ela o YouTube manda um cinza)
    e o canal for do próprio artista: em envio de fã a imagem pode ser qualquer coisa."""
    artist, channel = _words(meta.get("artist")), meta.get("channel") or ""
    if not channel.endswith(" - Topic") and not (artist and artist <= _words(channel)):
        return False
    r = requests.head(f"https://i.ytimg.com/vi/{meta['id']}/maxresdefault.jpg", timeout=10)
    return r.status_code == 200


def pick(results: list[dict], meta: dict) -> str:
    """Capa do iTunes do MESMO artista e da MESMA música ("" se nenhuma: capa errada é pior)."""
    artist, title = _words(meta.get("artist")), _title(meta.get("track") or meta.get("title"))
    for x in results:
        a, t = _words(x.get("artistName")), _title(x.get("trackName"))
        if artist and title and a and t and (artist <= a or a <= artist) and (title <= t or t <= title) \
                and x.get("artworkUrl100"):
            return x["artworkUrl100"].replace("100x100bb", "600x600bb")
    return ""


def auto(meta: dict) -> str:
    """Capa a usar no lugar da foto do YouTube, ou "" para manter a dele."""
    if youtube_ok(meta):
        return ""
    data = get_json("https://itunes.apple.com/search", {"term": query(meta), "entity": "song", "limit": 25,
                                                         "country": "BR", "media": "music"})
    return pick(data.get("results", []), meta)


def search(query: str, limit: int = 23) -> list[dict]:
    data = get_json("https://itunes.apple.com/search",
                    {"term": query, "entity": "album", "limit": limit, "media": "music"})
    out, seen = [], set()
    for x in data.get("results", []):
        art = x.get("artworkUrl100")
        if not art or art in seen:
            continue
        seen.add(art)
        out.append({"url": art.replace("100x100bb", "600x600bb"),
                    "title": x.get("collectionName"), "artist": x.get("artistName")})
    return out
