from app import youtube

LRC = [{"artist": "Vários", "track": "Vazou Na Braquiara", "duration": 165.0},
       {"artist": "Hugo & Guilherme", "track": "Vazou Na Braquiara (Ao Vivo)", "duration": 164.0},
       {"artist": "Hugo & Guilherme", "track": "Vazou Na Braquiara - Ao Vivo", "duration": 175.0}]


def run(monkeypatch, videos, query="vazou na braquiara"):
    if youtube.artist_songs.__name__ == "artist_songs":
        monkeypatch.setattr(youtube, "artist_songs", lambda q: None)
    monkeypatch.setattr(youtube, "_music_search", lambda q, n: [])
    monkeypatch.setattr(youtube, "_yt_search", lambda q, n: [dict(v) for v in videos])
    monkeypatch.setattr(youtube.lyrics, "lrclib_search", lambda p: LRC)
    return {r["id"]: r for r in youtube.search(query)["results"]}


def test_ao_vivo_oficial_com_letra_aparece_e_o_resto_segue_oculto(monkeypatch):
    got = run(monkeypatch, [
        {"id": "outro", "title": "Vazou na Braquiara (Ao Vivo)", "channel": "Cantor Qualquer", "duration": 164},
        {"id": "longo", "title": "Vazou na Braquiara (Ao Vivo)", "channel": "Hugo e Guilherme", "duration": 216},
        {"id": "certo", "title": "Vazou na Braquiara (Ao Vivo)", "channel": "Hugo e Guilherme", "duration": 164}])
    assert not got["certo"]["hidden"] and got["certo"]["lyrics_match"]["diff"] == 0
    assert got["outro"]["hidden"] and got["longo"]["hidden"]
    assert list(got)[0] == "certo"


def test_ao_vivo_no_nome_da_letra_nao_impede_o_match(monkeypatch):
    got = run(monkeypatch, [{"id": "dvd", "title": "Hugo e Guilherme - Vazou na Braquiara | DVD 062",
                             "channel": "Hugo e Guilherme", "duration": 175}])
    assert got["dvd"]["lyrics_match"]["duration"] == 175


def test_duracao_diferente_nao_casa():
    assert youtube.match_lyrics({"title": "Vazou na Braquiara", "channel": "x", "duration": 200}, LRC) is None
    assert youtube.match_lyrics({"title": "Vazou na Braquiara", "channel": "x"}, LRC) is None


def test_video_longo_curto_ou_sem_duracao_nao_aparece(monkeypatch):
    got = run(monkeypatch, [{"id": str(d), "title": "Vazou na Braquiara", "channel": "x", "duration": d}
                            for d in (None, 30, 200, 1800, 4200)])
    assert list(got) == ["200"]


def test_nome_sem_o_artista_na_frente(monkeypatch):
    got = run(monkeypatch, [
        {"id": "a", "title": "Fred & Fabrício - Te Busquei Nas Avenidas", "channel": "Fred e Fabrício", "duration": 268},
        {"id": "b", "title": "Te Busquei Nas Avenidas - Fred & Fabrício", "channel": "Fred e Fabrício", "duration": 268}])
    assert {(r["name"], r["by"]) for r in got.values()} == {("Te Busquei Nas Avenidas", "Fred & Fabrício")}


def test_so_e_artista_quando_a_busca_e_o_nome_dele():
    top = {"category": "Top result", "resultType": "artist", "artists": [{"name": " Fred & Fabrício", "id": "UC1"}]}
    assert youtube.is_artist("fred e fabricio", top) == "UC1"
    assert youtube.is_artist("fred e fabricio te busquei", top) is None
    assert youtube.is_artist("evidências", {"category": "Top result", "resultType": "song"}) is None
    assert youtube.is_artist("x", None) is None


def test_nome_de_artista_traz_so_as_oficiais(monkeypatch):
    song = {"id": "of", "title": "Vazou na Braquiara (Ao Vivo)", "track": "Vazou na Braquiara (Ao Vivo)",
            "artist": "Hugo & Guilherme", "channel": "Hugo & Guilherme", "duration": 164}
    monkeypatch.setattr(youtube, "artist_songs", lambda q: {"name": "Hugo & Guilherme", "songs": [song]})
    got = run(monkeypatch, [{"id": "outro", "title": "Hugo e Guilherme", "channel": "x", "duration": 200}], "hugo e guilherme")
    assert [(r["id"], r["hidden"]) for r in got.values()] == [("of", False)]
    assert got["of"]["lyrics_match"]
