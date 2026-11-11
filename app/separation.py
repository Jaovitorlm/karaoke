"""Separação em 3 stems: voz principal, backing vocals e instrumental.

Usa o pacote `audio-separator` (mesmos modelos do UVR / MVSEP) em duas passadas:
  1) BS-Roformer:            original  -> vocals_all + instrumental
  2) Mel-Roformer Karaoke:   vocals_all -> lead + backing
Os modelos são baixados automaticamente na primeira execução para ./models.
"""
import re
import shutil
import threading
from pathlib import Path

from .config import BACKING_MODEL, MODELS_DIR, SEP_OVERLAP, VOCAL_MODEL


def _run(model: str, src: Path, out_dir: Path) -> tuple[Path, Path]:
    from audio_separator.separator import Separator  # import pesado (torch)

    sep = Separator(
        output_dir=str(out_dir), model_file_dir=str(MODELS_DIR), output_format="WAV",
        # overlap padrão = 8 (8 passadas por trecho). 2 é ~4x mais rápido com perda mínima.
        mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                     "batch_size": 1, "overlap": SEP_OVERLAP, "pitch_shift": 0},
    )
    sep.load_model(model_filename=model)
    outputs = [out_dir / Path(p).name for p in sep.separate(str(src))]
    # O nome acumula tags: "original_(Vocals)_modelo1_(Instrumental)_modelo2.wav".
    # Só a ÚLTIMA tag diz qual stem este modelo gerou.
    def stem_of(p: Path) -> str:
        return re.findall(r"\(([^)]+)\)", p.name)[-1].lower()

    vocals = next(p for p in outputs if stem_of(p) == "vocals")
    other = next(p for p in outputs if p != vocals)
    del sep                                   # libera o modelo antes da próxima passada
    import gc

    import torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return vocals, other


class _TqdmWatcher:
    """O audio-separator não tem callback de progresso, mas usa tqdm por blocos. Lê as barras
    tqdm ativas a cada 0,5 s e repassa a fração (a de maior `total` é a da inferência)."""

    def __init__(self, on_frac) -> None:
        self.on_frac, self._stop = on_frac, threading.Event()

    def __enter__(self):
        from tqdm import tqdm

        def run():
            while not self._stop.wait(0.5):
                bars = [b for b in list(getattr(tqdm, "_instances", [])) if getattr(b, "total", None)]
                if bars:
                    b = max(bars, key=lambda b: b.total)
                    self.on_frac(min(1.0, b.n / b.total))
        threading.Thread(target=run, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop.set()


def separate(song_dir: Path, on_progress=None) -> None:
    src = song_dir / "original.wav"
    tmp = song_dir / "_sep"
    tmp.mkdir(exist_ok=True)
    report = on_progress or (lambda _: None)

    try:
        # Passada 1 (mix completo) e 2 (só a voz) levam tempos parecidos: metade da barra cada.
        with _TqdmWatcher(lambda f: report(0.5 * f)):
            vocals_all, instrumental = _run(VOCAL_MODEL, src, tmp)
        report(0.5)
        # No modelo karaoke, o stem "(Vocals)" é a voz principal e o outro contém os backing vocals.
        with _TqdmWatcher(lambda f: report(0.5 + 0.5 * f)):
            lead, backing = _run(BACKING_MODEL, vocals_all, tmp)
        report(1.0)

        instrumental.replace(song_dir / "instrumental.wav")
        lead.replace(song_dir / "lead.wav")
        backing.replace(song_dir / "backing.wav")
    finally:   # também quando falha: os intermediários (~130 MB) não servem para retomar
        shutil.rmtree(tmp, ignore_errors=True)
