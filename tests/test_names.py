"""Nome/artista no formato da biblioteca, gênero e o que a letra usa para buscar."""
import pytest

from app import genre, lyrics, names, youtube


@pytest.mark.parametrize("meta,title,artist", [
    # casos reais da biblioteca
    ({"title": "Pink Floyd – Time (Official Audio)", "artist": "Pink Floyd", "channel": "Pink Floyd"},
     "Time", "Pink Floyd"),
    ({"title": "Eminem - Rap God (Audio)", "track": "Rap God", "artist": "Eminem", "channel": "EminemMusic"},
     "Rap God", "Eminem"),
    ({"title": "Vida Vazia", "channel": "Bruno & Marrone"}, "Vida Vazia", "Bruno & Marrone"),
    ({"title": "Bijuteria", "track": "Bijuteria", "artist": "Bruno & Marrone", "channel": "Bruno & Marrone"},
     "Bijuteria", "Bruno & Marrone"),
    # sem artista informado: "Artista - Música"
    ({"title": "Cristiano Araújo - Efeitos [Vídeo Oficial]", "channel": "Canal Qualquer"},
     "Efeitos", "Cristiano Araújo"),
    ({"title": "Assino Com X", "channel": "Gilberto e Gilmar Oficial"}, "Assino Com X", "Gilberto e Gilmar"),
    ({"title": "Canarinho Prisioneiro", "channel": "Chico Rey & Paraná - Topic"},
     "Canarinho Prisioneiro", "Chico Rey & Paraná"),
    # "Música - Artista" e maiúsculas
    ({"title": "FRUTO ESPECIAL - Bruno & Marrone", "artist": "Bruno & Marrone"}, "Fruto Especial", "Bruno & Marrone"),
    # a versão faz parte do nome: fica
    ({"title": "Anjo Da Madrugada - Acústico De Primeira", "artist": "Fred & Fabrício"},
     "Anjo Da Madrugada - Acústico De Primeira", "Fred & Fabrício"),
    ({"title": "Evidências (Ao Vivo)", "artist": "Chitãozinho & Xororó"}, "Evidências (Ao Vivo)", "Chitãozinho & Xororó"),
    ({"title": "Patience (Remastered 2018)", "artist": "Guns N' Roses"}, "Patience", "Guns N' Roses"),
])
def test_clean(meta, title, artist):
    assert names.clean(meta) == {"title": title, "artist": artist}


def test_clean_nao_muda_o_que_ja_esta_limpo():
    meta = {"title": "Pink Floyd – Time (Official Audio)", "artist": "Pink Floyd"}
    once = names.clean(meta)
    assert names.clean({**meta, **once}) == once


def test_letra_busca_pelo_artista_e_titulo_limpos():
    assert lyrics.guess_artist_track({"title": "Time", "artist": "Pink Floyd"}) == ("Pink Floyd", "Time")
    # artista conhecido: o traço no título não é "Artista - Música"
    assert lyrics.guess_artist_track({"title": "Anjo Da Madrugada - Acústico", "artist": "Fred & Fabrício"}) == \
        ("Fred & Fabrício", "Anjo Da Madrugada - Acústico")
    assert lyrics.guess_artist_track({"title": "Tim Maia - Gostava Tanto De Você (Áudio Oficial)"}) == \
        ("Tim Maia", "Gostava Tanto De Você")


def test_genero_segue_o_do_mesmo_artista_na_biblioteca():
    songs = [{"id": "a", "artist": "Bruno & Marrone", "genre": "Sertanejo"},
             {"id": "b", "artist": "Pink Floyd", "genre": "Rock"}]
    assert genre.from_library({"id": "c", "artist": "bruno & marrone"}, songs) == "Sertanejo"
    assert genre.detect({"id": "c", "artist": "Bruno & Marrone", "title": "Bijuteria"}, songs) == "Sertanejo"
    assert genre.from_library({"id": "c", "artist": "Eminem"}, songs) == ""
    assert genre.from_library({"id": "a", "artist": "Bruno & Marrone"}, songs[:1]) == ""    # só ela mesma
    assert "música latina" in genre.VAGUE


def test_video_id():
    assert youtube.video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3") == "dQw4w9WgXcQ"
    assert youtube.video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.video_id("../settings.json") is None


@pytest.mark.parametrize("title,channel,query,kind", [
    ("Evidências", "Chitãozinho & Xororó - Topic", "evidencias", "track"),
    ("Evidências (Ao Vivo)", "Canal", "evidencias", "live"),
    ("Evidências (Ao Vivo)", "Canal", "evidencias ao vivo", "unknown"),      # pediu ao vivo: não penaliza
    ("Evidências - Karaokê", "Canal", "evidencias", "other_version"),
    ("Evidências (Clipe Oficial)", "Canal", "evidencias", "video"),
    ("Evidências (Áudio Oficial)", "Canal", "evidencias", "official_audio"),
])
def test_classify(title, channel, query, kind):
    assert youtube.classify({"title": title, "channel": channel}, query) == kind


def test_limite_de_duracao():
    assert youtube.too_long({"duration": 240}) is None
    assert youtube.too_long({}) is None                                      # duração desconhecida
    assert "limite" in youtube.too_long({"duration": 3 * 3600})
    assert "ao vivo" in youtube.too_long({"is_live": True})
