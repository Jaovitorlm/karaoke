from app import genre


def r(*pairs):
    return [{"artistName": a, "primaryGenreName": g} for a, g in pairs]


def test_sertanejo_nao_vira_pop():
    res = r(("César Menotti & Fabiano", "Pop"), ("César Menotti & Fabiano", "Pop"), ("Aviões do Forró", "Forró"),
            ("César Menotti & Fabiano & Mari Fernandez", "Sertanejo"), ("César Menotti & Fabiano", "Sertanejo"))
    assert genre.pick(res, "César Menotti, Fabiano") == "Sertanejo"


def test_outros_artistas_nao_contam():
    res = r(("Tim Maia", "MPB"), ("Outro", "Rock"), ("Outra", "Rock"))
    assert genre.pick(res, "Tim Maia") == "MPB"


def test_pop_de_verdade_e_vago():
    assert genre.pick(r(("Avril Lavigne", "Pop")), "Avril Lavigne") == "Pop"
    assert genre.pick(r(("X", "Brasileira")), "X") == ""
