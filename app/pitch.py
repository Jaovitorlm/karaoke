"""Gera o 'gabarito' de afinação: curva de notas MIDI da voz principal."""
import json
from pathlib import Path

import numpy as np

HOP_SECONDS = 0.02  # 50 quadros por segundo
MIN_RUN = 3         # trechos de nota mais curtos que isso (60 ms) são ruído, não canto
VERSION = 2         # 1 = filtrava por prob > 0.5 e perdia ~70% das notas (curva em "poeira")


def voiced_mask(voiced: np.ndarray, rms: np.ndarray) -> np.ndarray:
    """Quadros que entram no gabarito: onde o pYIN decidiu que há voz E ela soa de verdade.

    A decisão com/sem voz é a do próprio pYIN (`voiced`, saída do Viterbi dele). A 3ª saída
    (`voiced_probs`) NÃO serve de limiar: nos quadros cantados a mediana dela é ~0,3, então
    `prob > 0.5` jogava fora a maior parte das notas e picotava as que sobravam.
    O portão de energia é relativo ao volume da própria voz (6% do nível alto): um percentil
    fixo do tempo total cortava canto de verdade em músicas com voz o tempo todo (rap)."""
    loud = rms[rms > 1e-4]
    ok = voiced & (rms > (0.06 * np.percentile(loud, 95) if len(loud) else np.inf))
    edges = np.flatnonzero(np.diff(np.r_[0, ok.astype(np.int8), 0]))
    for a, b in zip(edges[::2], edges[1::2]):
        if b - a < MIN_RUN:
            ok[a:b] = False
    return ok


def is_current(song_dir: Path) -> bool:
    """O gabarito existe e foi gerado por esta versão? (os antigos são refeitos ao reprocessar)"""
    try:
        with open(song_dir / "pitch.json", encoding="utf-8") as f:
            return f'"version": {VERSION},' in f.read(40)
    except OSError:
        return False


def extract(song_dir: Path) -> None:
    import librosa

    sr = 16000
    y, _ = librosa.load(song_dir / "lead.wav", sr=sr, mono=True)
    hop = int(sr * HOP_SECONDS)
    f0, voiced, _ = librosa.pyin(
        y, fmin=librosa.note_to_hz("C2"), fmax=librosa.note_to_hz("C6"),
        sr=sr, frame_length=1024, hop_length=hop,
    )
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    rms = np.pad(rms, (0, max(0, len(f0) - len(rms))))[: len(f0)]
    ok = voiced_mask(voiced, rms)
    midi = np.where(ok, librosa.hz_to_midi(np.nan_to_num(f0, nan=1.0)), np.nan)

    data = {
        "version": VERSION,
        "hop": HOP_SECONDS,
        "midi": [None if np.isnan(m) else round(float(m), 2) for m in midi],
    }
    tmp = song_dir / "pitch.json.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(song_dir / "pitch.json")
