"""Endereço público pela internet via Cloudflare Tunnel ("quick tunnel": grátis, sem conta).

Com ele a TV e os celulares da festa acessam o PC de casa de qualquer rede, por HTTPS.
O endereço (https://<palavras>.trycloudflare.com) muda a cada vez que o túnel sobe; para um
endereço fixo, use um túnel nomeado/Tailscale Funnel e informe-o em KARAOKE_PUBLIC_URL.
"""
from __future__ import annotations

import atexit
import ctypes
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CANDIDATES = [r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe"]

public_url: str | None = os.getenv("KARAOKE_PUBLIC_URL") or None
status = "off"              # off | starting | on | error | missing
_proc: subprocess.Popen | None = None
_stopping = False


def _exe() -> str | None:
    return shutil.which("cloudflared") or next((p for p in CANDIDATES if Path(p).exists()), None)


_job = None                # fica aberto enquanto este processo viver


def _die_with_me(proc: subprocess.Popen) -> bool:
    """Prende o processo a este por um "job" do Windows: quando o karaokê termina, de qualquer jeito,
    o Windows encerra o túnel. Fechar a janela no X mata o Python sem rodar o atexit, e os túneis
    iam se acumulando."""
    global _job
    if os.name != "nt":
        return False
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [w.LPVOID, w.LPCWSTR], w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    if _job is None:
        job, info = k.CreateJobObjectW(None, None), Extended()
        info.Basic.LimitFlags = 0x2000                      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            print("[túnel] não consegui prender o túnel ao karaokê:", ctypes.get_last_error())
            return False
        _job = job
    return bool(k.AssignProcessToJobObject(_job, int(proc._handle)))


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
    _die_with_me(_proc)
    atexit.register(stop)
    threading.Thread(target=_watch, args=(_proc, port), daemon=True).start()


def _watch(proc: subprocess.Popen, port: int) -> None:
    global public_url, status
    for line in proc.stdout:
        m = URL_RE.search(line)
        if m and not public_url:
            public_url, status = m.group(0), "on"
            print(f"\n[túnel] Endereço da festa: {public_url}\n", flush=True)
    status = "error"
    public_url = None
    if not _stopping:                       # caiu: sobe de novo sozinho (o endereço muda)
        print("[túnel] caiu; abrindo outro em 5 s.", flush=True)
        time.sleep(5)
        if not _stopping:
            start(port)


def stop() -> None:
    global _stopping
    _stopping = True
    if _proc and _proc.poll() is None:
        _proc.terminate()
