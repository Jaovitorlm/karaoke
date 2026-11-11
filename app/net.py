"""Consulta HTTP simples a APIs públicas que devolvem JSON (LRCLIB, iTunes)."""
import json
import urllib.parse
import urllib.request

HEADERS = {"User-Agent": "karaoke-local/0.1"}


def get_json(url: str, params: dict | None = None, timeout: float = 15):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
        return json.load(r)
