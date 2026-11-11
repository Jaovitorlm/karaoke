"""Gênero musical de cada música, para as abas da biblioteca.

Palpite automático pela busca pública do iTunes (a mesma das capas); o usuário corrige no PC.
"""
import collections
import json
import re
import urllib.parse
import urllib.request

# Abas sugeridas ao corrigir o gênero no PC (as que já existem na biblioteca entram também).
COMMON = ["Sertanejo", "Rock", "Pop", "MPB", "Rap", "Pagode", "Samba", "Forró", "Funk", "Eletrônica",
          "Gospel", "Reggae", "Outros"]
# iTunes → nome da aba. O que não está aqui fica como veio.
ALIASES = {
    "hard rock": "Rock", "metal": "Rock", "heavy metal": "Rock", "alternativo": "Rock", "alternative": "Rock",
    "indie rock": "Rock", "rock clássico": "Rock", "classic rock": "Rock", "punk": "Rock", "rock y alternativo": "Rock",
    "hip-hop/rap": "Rap", "hip hop/rap": "Rap", "hip-hop": "Rap", "rap": "Rap",
    "dance": "Eletrônica", "electronic": "Eletrônica", "eletrônica": "Eletrônica", "house": "Eletrônica",
    "música religiosa": "Gospel", "christian & gospel": "Gospel", "gospel": "Gospel", "cristã e gospel": "Gospel",
    "r&b/soul": "Pop", "pop latino": "Pop", "latin": "Pop", "singer/songwriter": "Pop", "cantor/compositor": "Pop",
    "forro": "Forró", "axé": "Axé", "funk carioca": "Funk", "baile funk": "Funk", "country": "Country",
}
VAGUE = {"brasileira", "brazilian", "música do mundo", "worldwide", "world", "soundtrack", "trilha sonora"}
NOISE = re.compile(r"\((official|oficial|audio|áudio|video|vídeo|lyric|letra|ao vivo)[^)]*\)|\|.*$| - topic$", re.I)


def query(meta: dict) -> str:
    artist = meta.get("artist") or ""
    track = meta.get("track") or meta.get("title") or ""
    if not meta.get("artist") and " - " not in track:        # título sem artista: usa o canal
        artist = meta.get("channel") or ""
    return NOISE.sub("", f"{artist} {track}").replace(" - ", " ").strip()


def detect(meta: dict) -> str:
    """Gênero mais provável ("" se não achar). Ignora rótulos vagos quando há um específico."""
    q = query(meta)
    if not q:
        return ""
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": q, "entity": "song", "limit": 8, "country": "BR", "media": "music"})
    req = urllib.request.Request(url, headers={"User-Agent": "karaoke-local/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        results = json.load(r).get("results", [])
    names = [x["primaryGenreName"] for x in results if x.get("primaryGenreName")]
    specific = [n for n in names if n.lower() not in VAGUE]
    if not specific:
        return ""
    top = collections.Counter(specific).most_common(1)[0][0]
    return ALIASES.get(top.lower(), top)
