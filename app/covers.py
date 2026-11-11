"""Capas de álbum pela busca pública do iTunes (gratuita, sem chave)."""
import json
import urllib.parse
import urllib.request


def search(query: str, limit: int = 23) -> list[dict]:
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": query, "entity": "album", "limit": limit, "media": "music"})
    req = urllib.request.Request(url, headers={"User-Agent": "karaoke-local/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
    out, seen = [], set()
    for x in data.get("results", []):
        art = x.get("artworkUrl100")
        if not art or art in seen:
            continue
        seen.add(art)
        out.append({"url": art.replace("100x100bb", "600x600bb"),
                    "title": x.get("collectionName"), "artist": x.get("artistName")})
    return out
