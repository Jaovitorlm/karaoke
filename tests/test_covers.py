from app import covers


def test_capa_so_do_mesmo_artista_e_musica():
    res = [{"artistName": "Outro", "trackName": "Rebolation", "artworkUrl100": "a/100x100bb.jpg"},
           {"artistName": "Parangolé", "trackName": "Tchubirabirom", "artworkUrl100": "b/100x100bb.jpg"},
           {"artistName": "Parangolé", "trackName": "Rebolation (Ao Vivo)", "artworkUrl100": "c/100x100bb.jpg"}]
    assert covers.pick(res, {"artist": "Parangolé", "title": "Rebolation"}) == "c/600x600bb.jpg"
    assert covers.pick(res[:2], {"artist": "Parangolé", "title": "Rebolation"}) == ""
