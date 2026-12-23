"""Gênero musical de cada música, para as abas da biblioteca.

Palpite automático pela busca pública do iTunes (a mesma das capas); o usuário corrige no PC.
"""
import collections
import re
import unicodedata

from .net import get_json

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
    "r&b/soul": "Pop", "pop latino": "Pop", "singer/songwriter": "Pop", "cantor/compositor": "Pop",
    "forro": "Forró", "axé": "Axé", "funk carioca": "Funk", "baile funk": "Funk", "country": "Country",
    "música para crianças": "Infantil", "children's music": "Infantil", "infantil": "Infantil",
}
# Rótulos que não dizem o gênero. "Música latina" entra aqui: o iTunes põe sertanejo antigo nela.
VAGUE = {"brasileira", "brazilian", "música do mundo", "worldwide", "world", "soundtrack", "trilha sonora",
         "música latina", "musica latina", "latina", "latin", "latino"}
NOISE = re.compile(r"\((official|oficial|audio|áudio|video|vídeo|lyric|letra|ao vivo)[^)]*\)|\|.*$| - topic$", re.I)


def query(meta: dict) -> str:
    artist = meta.get("artist") or ""
    track = meta.get("track") or meta.get("title") or ""
    if not meta.get("artist") and " - " not in track:        # título sem artista: usa o canal
        artist = meta.get("channel") or ""
    return NOISE.sub("", f"{artist} {track}").replace(" - ", " ").strip()


def _key(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").casefold())
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not unicodedata.combining(c)))


def from_library(meta: dict, songs: list[dict]) -> str:
    """Gênero que as outras músicas do MESMO artista já têm na biblioteca ("" se nenhuma).
    Vale mais que o palpite do iTunes: inclui o que o usuário corrigiu à mão."""
    artist = _key(meta.get("artist"))
    seen = [m["genre"] for m in songs if artist and m.get("genre") and m.get("id") != meta.get("id")
            and _key(m.get("artist")) == artist]
    return collections.Counter(seen).most_common(1)[0][0] if seen else ""


def _words(s: str) -> set[str]:
    s = unicodedata.normalize("NFKD", (s or "").casefold())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return set(re.findall(r"\w+", s)) - {"e", "and", "y", "feat", "ft", "part"}


def pick(results: list[dict], artist: str = "") -> str:
    """Gênero mais comum nos resultados do iTunes. Contam só os do próprio artista (regravações e
    músicas parecidas confundiam), e "Pop" vale metade: o iTunes o usa como rótulo genérico para
    sertanejo e MPB (César Menotti & Fabiano caía em Pop)."""
    want = _words(artist)
    same = [x for x in results if want and (w := _words(x.get("artistName"))) and (want <= w or w <= want)]
    for group in (same, results):
        score = collections.Counter()
        for x in group:
            name = x.get("primaryGenreName") or ""
            if name and name.lower() not in VAGUE:
                name = ALIASES.get(name.lower(), name)
                score[name] += 1 if name == "Pop" else 2
        if score:
            return score.most_common(1)[0][0]
    return ""


def detect(meta: dict, songs: list[dict] = ()) -> str:
    """Gênero mais provável ("" se não achar): o do mesmo artista na biblioteca; senão o do
    iTunes, ignorando rótulos vagos quando há um específico."""
    known = from_library(meta, list(songs))
    if known:
        return known
    q = query(meta)
    if not q:
        return ""
    results = get_json("https://itunes.apple.com/search",
                       {"term": q, "entity": "song", "limit": 25, "country": "BR", "media": "music"}).get("results", [])
    return pick(results, meta.get("artist") or "")
