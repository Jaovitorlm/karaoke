import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = Path(os.getenv("KARAOKE_LIBRARY", ROOT / "library"))
MODELS_DIR = Path(os.getenv("KARAOKE_MODELS", ROOT / "models"))
WEB_DIR = ROOT / "web"

# Passo 1: separa voz (todas) x instrumental
VOCAL_MODEL = os.getenv("KARAOKE_VOCAL_MODEL", "model_bs_roformer_ep_317_sdr_12.9755.ckpt")
# Passo 2: separa voz principal x backing vocals (modelo "karaoke")
BACKING_MODEL = os.getenv("KARAOKE_BV_MODEL", "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt")

# Sobreposição de janelas na separação (Roformer): maior = melhor e mais lento (padrão do UVR: 8)
SEP_OVERLAP = int(os.getenv("KARAOKE_SEP_OVERLAP", "2"))

# Diferença máxima (s) entre a duração do vídeo e a da letra sincronizada no LRCLIB
DURATION_TOL = float(os.getenv("KARAOKE_DURATION_TOL", "3"))

# Duração máxima de um vídeo (min). Acima disso — ou transmissão ao vivo — não é baixado: um
# convidado não consegue pôr um vídeo de 10 h para baixar, converter e enviar ao MVSEP.
MAX_SECONDS = 60 * float(os.getenv("KARAOKE_MAX_MINUTES", "15"))

# Se o YouTube pedir "confirme que não é um robô": cookies de um navegador logado.
# Ex.: KARAOKE_COOKIES_BROWSER=firefox  (o Chrome no Windows criptografa cookies e o yt-dlp não lê)
#      KARAOKE_COOKIES_FILE=cookies.txt (exportado com extensão "Get cookies.txt LOCALLY")
COOKIES_BROWSER = os.getenv("KARAOKE_COOKIES_BROWSER", "")
COOKIES_FILE = os.getenv("KARAOKE_COOKIES_FILE", "")

# large-v3-turbo: bem melhor que o "small" em canto/português e cabe nos 4 GB de VRAM (~1,6 GB)
WHISPER_MODEL = os.getenv("KARAOKE_WHISPER_MODEL", "large-v3-turbo")

# --festa também atende a rede local (a TV abre http://<ip do PC>:8000, sem depender da internet);
# de fora do PC continuam valendo os limites de access.py.
HOST = os.getenv("KARAOKE_HOST") or ("0.0.0.0" if {"--festa", "--party"} & set(sys.argv) else "127.0.0.1")
PORT = int(os.getenv("KARAOKE_PORT", "8000"))

STEMS = ("lead", "backing", "instrumental")

def _ensure_on_path(exe: str, *globs: str) -> None:
    """Terminal aberto antes de instalar via winget não tem o PATH novo: procura e adiciona."""
    if shutil.which(exe):
        return
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet"
    for pattern in globs:
        for hit in base.glob(pattern):
            os.environ["PATH"] = str(hit.parent) + os.pathsep + os.environ["PATH"]
            return


def _register_cuda12_dlls() -> None:
    """O Whisper (ctranslate2) precisa da cuBLAS da CUDA 12, mas o torch usa a CUDA 13.
    A cuBLAS 12 vem do pacote pip nvidia-cublas-cu12; aqui a pasta dela entra na busca de DLLs."""
    try:
        import nvidia
    except ImportError:
        return
    for root in nvidia.__path__:
        for sub in ("cublas", "cudnn"):
            dll_dir = Path(root) / sub / "bin"
            if dll_dir.is_dir():
                os.environ["PATH"] = str(dll_dir) + os.pathsep + os.environ["PATH"]
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(str(dll_dir))


_register_cuda12_dlls()
_ensure_on_path("deno", "Links/deno.exe", "Packages/DenoLand.Deno*/**/deno.exe")
_ensure_on_path("ffmpeg", "Links/ffmpeg.exe", "Packages/Gyan.FFmpeg*/**/bin/ffmpeg.exe")

LIBRARY.mkdir(parents=True, exist_ok=True)
MODELS_DIR.mkdir(parents=True, exist_ok=True)
