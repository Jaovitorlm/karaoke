import threading

from app import pipeline


def test_genero_ja_na_adicao_sem_apagar_o_escolhido(monkeypatch):
    p = pipeline.Pipeline.__new__(pipeline.Pipeline)
    p.live, p._lock = {}, threading.Lock()
    saved = []
    disk = {"id": "x", "artist": "A", "status": "queued"}
    monkeypatch.setattr(pipeline, "list_songs", lambda: [])
    monkeypatch.setattr(pipeline, "load", lambda i: dict(disk) if disk else None)
    monkeypatch.setattr(pipeline, "save", saved.append)
    monkeypatch.setattr(pipeline.genre, "detect", lambda m, s: "Sertanejo")
    p._early_genre(dict(disk))
    assert saved[0]["genre"] == "Sertanejo"
    disk["genre"] = "Rock"                 # corrigido à mão enquanto consultava
    p._early_genre({"id": "x"})
    disk.clear()                           # excluída enquanto consultava
    p._early_genre({"id": "x"})
    assert len(saved) == 1
