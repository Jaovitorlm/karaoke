from app import lyrics

HEARD = "cheia de manias toda dengosa se estou na sua casa quero ir num cinema".split()
WRONG = "[00:24.01] Cheia de manias\n[00:27.99] Toda dengosa\n[00:31.00] Di-di-diê"
RIGHT = "[00:25.07] Cheia de manias, toda dengosa\n[00:30.00] Se estou na sua casa\n[00:32.00] Quero ir num cinema"


def test_escolhe_pela_voz_e_nao_pela_duracao(monkeypatch):
    base = {"artistName": "Raça Negra", "trackName": "Cheia de Manias"}
    found = [dict(base, duration=254, syncedLyrics=WRONG), dict(base, duration=211, syncedLyrics=RIGHT),
             dict(base, artistName="Outro", duration=254, syncedLyrics=RIGHT + "\noutra")]
    monkeypatch.setattr(lyrics, "get_json", lambda *a, **k: found)
    out = lyrics.alternatives({"artist": "Raça Negra", "title": "Cheia de Manias", "duration": 254}, WRONG, HEARD)
    assert out == [lyrics.plain(RIGHT), lyrics.plain(WRONG)]
