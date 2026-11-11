"""Capas de álbum pela busca pública do iTunes (gratuita, sem chave)."""
from .net import get_json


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
