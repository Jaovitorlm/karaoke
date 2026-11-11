"""Transposição (pitch) e ajuste de andamento (tempo) renderizados com ffmpeg, com cache.

Usa o filtro `rubberband` (alta qualidade, preserva formantes) quando o ffmpeg o tiver;
caso contrário cai para asetrate+atempo (funciona em qualquer ffmpeg, qualidade menor).
"""
import subprocess
import threading
from functools import lru_cache
from pathlib import Path

SR = 44100
_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


@lru_cache(maxsize=1)
def has_rubberband() -> bool:
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return False
    return " rubberband " in out


def _atempo_chain(factor: float) -> list[str]:
    parts = []
    while factor > 2.0:
        parts.append("atempo=2.0")
        factor /= 2.0
    while factor < 0.5:
        parts.append("atempo=0.5")
        factor /= 0.5
    parts.append(f"atempo={factor:.6f}")
    return parts


def _filter(semitones: int, tempo: float) -> str:
    ratio = 2 ** (semitones / 12)
    if has_rubberband():
        return f"rubberband=pitch={ratio:.6f}:tempo={tempo:.4f}:formant=preserved:pitchq=quality"
    chain = [f"aresample={SR}"]
    if semitones:
        chain += [f"asetrate={SR * ratio:.2f}", f"aresample={SR}"]
    chain += _atempo_chain(tempo / ratio)
    return ",".join(chain)


def _lock_for(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


# Mixagens prontas para aparelho fraco (TV, celular): UM arquivo AAC de ~5 MB em vez de 3 WAV de
# ~45 MB cada decodificados em memória. Peso de cada faixa: (instrumental, backing, voz principal).
MIXES = {
    "karaoke": (1.0, 0.8, 0.0),     # sem a voz principal
    "guide": (1.0, 0.8, 0.3),       # voz principal baixinha, como guia
    "original": (1.0, 1.0, 1.0),
}


def mix(song_dir: Path, name: str) -> Path:
    """Renderiza (uma vez) a mixagem `name` em cache/mix_<name>.m4a. ~4 s para 4 min de música."""
    weights = MIXES[name]
    stems = [song_dir / f"{s}.wav" for s in ("instrumental", "backing", "lead")]
    out = song_dir / "cache" / f"mix_{name}.m4a"
    with _lock_for(out):
        newest = max(p.stat().st_mtime for p in stems)
        if out.exists() and out.stat().st_mtime >= newest:
            return out
        out.parent.mkdir(exist_ok=True)
        tmp = out.with_name(out.stem + ".tmp.m4a")
        used = [(p, w) for p, w in zip(stems, weights) if w > 0]
        inputs = [a for p, _ in used for a in ("-i", str(p))]
        ws = " ".join(f"{w:g}" for _, w in used)
        graph = f"{''.join(f'[{i}]' for i in range(len(used)))}amix=inputs={len(used)}:weights={ws}:normalize=0," \
                "alimiter=limit=0.97:level=false"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", graph,
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp)], check=True)
        tmp.replace(out)
    return out


def render(song_dir: Path, stem: str, semitones: int, tempo: float) -> Path:
    src = song_dir / f"{stem}.wav"
    if semitones == 0 and abs(tempo - 1.0) < 1e-3:
        return src
    out = song_dir / "cache" / f"{stem}_p{semitones:+d}_t{tempo:.2f}.flac"
    with _locks_guard:
        lock = _locks.setdefault(out, threading.Lock())
    with lock:
        if not out.exists():
            out.parent.mkdir(exist_ok=True)
            tmp = out.with_suffix(".tmp.flac")
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                 "-af", _filter(semitones, tempo), "-c:a", "flac", str(tmp)],
                check=True,
            )
            tmp.replace(out)
    return out
