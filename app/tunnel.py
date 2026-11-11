"""Endereço público pela internet via Cloudflare Tunnel ("quick tunnel": grátis, sem conta).

Com ele a TV e os celulares da festa acessam o PC de casa de qualquer rede, por HTTPS.
O endereço (https://<palavras>.trycloudflare.com) muda a cada vez que o túnel sobe; para um
endereço fixo, use um túnel nomeado/Tailscale Funnel e informe-o em KARAOKE_PUBLIC_URL.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CANDIDATES = [r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe"]

public_url: str | None = os.getenv("KARAOKE_PUBLIC_URL") or None
status = "off"              # off | starting | on | error | missing
_proc: subprocess.Popen | None = None


def _exe() -> str | None:
    return shutil.which("cloudflared") or next((p for p in CANDIDATES if Path(p).exists()), None)


def start(port: int) -> None:
    global _proc, status
    if public_url:          # endereço fixo configurado: não sobe o quick tunnel
        status = "on"
        return
    exe = _exe()
    if not exe:
        status = "missing"
        print("[túnel] cloudflared não encontrado. Instale com: winget install Cloudflare.cloudflared")
        return
    status = "starting"
    _proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    atexit.register(stop)
    threading.Thread(target=_watch, args=(_proc,), daemon=True).start()


def _watch(proc: subprocess.Popen) -> None:
    global public_url, status
    for line in proc.stdout:
        m = URL_RE.search(line)
        if m and not public_url:
            public_url, status = m.group(0), "on"
            print(f"\n[túnel] Endereço da festa: {public_url}\n", flush=True)
    status = "error"
    public_url = None
    print("[túnel] cloudflared encerrou.")


def stop() -> None:
    if _proc and _proc.poll() is None:
        _proc.terminate()
