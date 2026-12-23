"""A fronteira de segurança: o que a TV e os celulares (de fora do PC) podem fazer."""
from types import SimpleNamespace

import pytest

from app import access


def request(client="127.0.0.1", host="127.0.0.1:8000", method="GET", **headers):
    headers = {"host": host, **{k.replace("_", "-"): v for k, v in headers.items()}}
    return SimpleNamespace(client=SimpleNamespace(host=client), headers=headers, method=method,
                           url=SimpleNamespace(hostname=host.rsplit(":", 1)[0], scheme="http"))


def test_o_proprio_pc_e_local():
    assert access.is_local(request())
    assert access.is_local(request(host="localhost:8000"))


def test_tunel_nao_e_local():
    # o cloudflared entrega a partir de 127.0.0.1, com os cabeçalhos do Cloudflare e o Host público
    assert not access.is_local(request(host="abc.trycloudflare.com", cf_connecting_ip="1.2.3.4"))
    assert not access.is_local(request(x_forwarded_for="1.2.3.4"))


def test_host_de_fora_nao_e_local_mesmo_sem_cabecalho_de_proxy():
    assert not access.is_local(request(host="abc.trycloudflare.com"))
    assert not access.is_local(request(host="site-malicioso.example:8000"))      # DNS rebinding


def test_outro_aparelho_da_rede_nao_e_local():
    assert not access.is_local(request(client="192.168.0.20", host="192.168.0.10:8000"))


@pytest.mark.parametrize("method,path", [
    ("GET", "/tv.html"), ("GET", "/celular.html"), ("GET", "/api/songs"), ("GET", "/api/search"),
    ("GET", "/api/songs/dQw4w9WgXcQ"), ("GET", "/api/songs/dQw4w9WgXcQ/mix"),
    ("GET", "/api/songs/dQw4w9WgXcQ/lyrics"), ("GET", "/api/songs/dQw4w9WgXcQ/alignment"),
    ("POST", "/api/songs"), ("POST", "/api/tv/command"), ("POST", "/api/tv/next"),
])
def test_de_fora_pode(method, path):
    assert access.allowed(path, method, local=False)


@pytest.mark.parametrize("method,path", [
    ("GET", "/"), ("GET", "/index.html"), ("GET", "/app.js"), ("GET", "/api/settings"),
    ("GET", "/api/preview/dQw4w9WgXcQ"), ("GET", "/api/songs/dQw4w9WgXcQ/pitch"),
    ("GET", "/api/songs/dQw4w9WgXcQ/stems/lead"), ("GET", "/api/songs/../settings.json"),
    ("DELETE", "/api/songs/dQw4w9WgXcQ"), ("PUT", "/api/settings"),
    ("PUT", "/api/songs/dQw4w9WgXcQ/lyrics"), ("PUT", "/api/songs/dQw4w9WgXcQ/info"),
    ("POST", "/api/songs/dQw4w9WgXcQ/retry"), ("POST", "/api/songs/dQw4w9WgXcQ/local"),
    ("POST", "/api/songs/dQw4w9WgXcQ/transcribe"), ("POST", "/api/songs/dQw4w9WgXcQ/realign"),
])
def test_de_fora_nao_pode(method, path):
    assert not access.allowed(path, method, local=False)


def test_no_pc_pode_tudo():
    assert access.allowed("/api/settings", "PUT", local=True)
    assert access.allowed("/api/songs/dQw4w9WgXcQ", "DELETE", local=True)


def test_escrita_vinda_de_outro_site_e_barrada():
    assert access.same_origin(request(method="POST", origin="http://127.0.0.1:8000"))
    assert access.same_origin(request(method="POST"))                      # sem Origin (curl, app)
    assert access.same_origin(request(method="GET", origin="https://outro.example"))
    assert not access.same_origin(request(method="POST", origin="https://outro.example"))
    assert not access.same_origin(request(method="DELETE", origin="https://outro.example"))


def test_previa_no_celular():
    assert access.allowed("/api/clip/ABHwqe1Y6vo", "GET", False)
    assert not access.allowed("/api/clip/../settings", "GET", False)
    assert not access.allowed("/api/preview/ABHwqe1Y6vo", "GET", False)
