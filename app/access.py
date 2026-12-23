"""Quem pode fazer o quê quando o app é acessado de fora do PC (rede local ou túnel).

  O próprio PC (127.0.0.1, sem passar por proxy/túnel): tudo.
  Qualquer outro aparelho (a TV, os celulares de quem leu o QR code): ver a biblioteca, buscar,
  adicionar músicas, tocar na TV. Não exclui, não reprocessa, não edita letra, não vê configurações.

O túnel (cloudflared) entrega as requisições a partir de 127.0.0.1; por isso "local" exige também
a ausência dos cabeçalhos que proxies e o Cloudflare acrescentam E que o endereço pedido (Host)
seja o do próprio PC — pelo túnel o Host é o endereço público, e isso também barra um site que
aponte o próprio domínio para 127.0.0.1 (DNS rebinding).
"""
from __future__ import annotations

import re

from fastapi import Request

PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "forwarded", "x-real-ip", "cf-ray")

LOOPBACK = ("127.0.0.1", "::1", "localhost")

REMOTE_GET = {"/tv.html", "/tv.js", "/tv.css", "/celular.html", "/celular.js", "/common.js", "/style.css",
              "/sons/rufar.mp3", "/sons/aplausos.mp3", "/sons/show.mp3", "/sons/show100.mp3",
              "/api/songs", "/api/search", "/api/events", "/api/poll", "/api/tv", "/api/qr.svg"}
REMOTE_GET_RE = re.compile(r"^/api/songs/[\w-]+(/(lyrics|alignment|mix))?$|^/api/clip/[\w-]{11}$")
REMOTE_POST = {"/api/songs", "/api/tv/command", "/api/tv/state", "/api/tv/next", "/api/tv/next/remove",
               "/api/tv/next/take"}


def is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    if host not in LOOPBACK or request.url.hostname not in LOOPBACK:
        return False
    return not any(h in request.headers for h in PROXY_HEADERS)


def allowed(path: str, method: str, local: bool) -> bool:
    if local:
        return True
    if method in ("GET", "HEAD"):
        return path in REMOTE_GET or bool(REMOTE_GET_RE.match(path))
    return method == "POST" and path in REMOTE_POST


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" \
        or "https" in request.headers.get("cf-visitor", "")


def same_origin(request: Request) -> bool:
    """Bloqueia escrita vinda de outro site (um site qualquer aberto no PC não pode mandar o
    servidor local excluir músicas ou gastar o MVSEP). Sem cabeçalho Origin: deixa passar."""
    origin = request.headers.get("origin")
    if not origin or request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    host = origin.split("://", 1)[-1].rstrip("/")
    return host in {request.headers.get("host"), request.headers.get("x-forwarded-host")}
