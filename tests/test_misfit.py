from app.pipeline import MISFIT, misfit


def line(start, end, conf, n=5):
    return {"start": start, "end": end, "conf": conf, "words": [{}] * n}


def test_letra_certa_e_letra_de_outra_gravacao():
    good = [line(i * 4, i * 4 + 3, 0.8) for i in range(9)]
    assert misfit(good + [line(40, 43, 0.05)]) < MISFIT
    assert misfit(good[:5] + [line(30, 30.1, 0.8)] * 5) >= MISFIT
    assert misfit([]) == 0
