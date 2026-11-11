"""Partes puras do alinhador (não usam GPU nem modelo)."""
import string

from app import aligner

VOCAB = {"-": 0, **{c: i + 1 for i, c in enumerate(string.ascii_lowercase + "'")}}


def test_parse_lrc_com_tempos_offset_e_metadados():
    lines = aligner.parse_lyrics("[ar:Fulano]\n[offset:500]\n[00:12.50]Primeira linha\n[00:10.00][01:00.00]Refrão aqui\n\n", VOCAB)
    assert [(l.text, l.anchor) for l in lines] == [("Refrão aqui", 9.5), ("Primeira linha", 12.0), ("Refrão aqui", 59.5)]
    assert [w.text for w in lines[0].words] == ["Refrão", "aqui"]


def test_parse_texto_puro_e_backing_entre_parenteses():
    lines = aligner.parse_lyrics("Canta comigo (oh oh oh) agora", VOCAB)
    assert lines[0].anchor is None
    assert [w.backing for w in lines[0].words] == [False, False, True, True, True, False]


def test_normaliza_acentos_para_as_letras_do_modelo():
    assert aligner._normalize("Coração!", VOCAB) == [VOCAB[c] for c in "coracao"]


def _line(start, end, conf=0.9, kind="aligned", n=2):
    step = (end - start) / n
    words = [{"text": f"p{k}", "start": start + k * step, "end": start + (k + 1) * step, "conf": conf, "kind": kind}
             for k in range(n)]
    return {"start": start, "end": end, "text": " ".join(w["text"] for w in words), "conf": conf, "words": words}


def _coerente(result):
    flat = [w for l in result for w in l["words"]]
    assert all(w["start"] <= w["end"] for w in flat)
    assert all(a["start"] <= b["start"] and a["end"] <= b["start"] for a, b in zip(flat, flat[1:]))
    assert all(l["start"] == l["words"][0]["start"] and l["end"] == l["words"][-1]["end"] for l in result)


def test_settle_corta_o_verso_que_passa_do_proximo():
    result = [_line(0, 6), _line(5, 8)]
    aligner._settle(result)
    _coerente(result)
    assert result[0]["end"] == 5 and result[1]["start"] == 5


def test_settle_reencaixa_verso_fora_de_ordem_sem_mexer_nos_bons():
    result = [_line(10, 12), _line(2, 3, conf=0.0, kind="estimated"), _line(20, 22)]
    aligner._settle(result)
    _coerente(result)
    assert (result[0]["start"], result[2]["start"]) == (10, 20)       # os confiáveis ficam
    assert 12 <= result[1]["start"] < 20
    assert all(w["kind"] == "estimated" for w in result[1]["words"])


def test_enhanced_lrc():
    out = aligner.to_enhanced_lrc([_line(61.5, 63.5)])
    assert out == "[01:01.50]<01:01.50>p0 <01:02.50>p1 <01:03.50>"


def test_deslocamento_local_corrige_trecho_e_ignora_verso_isolado():
    # letra inteira 12 s atrasada (versos medidos ≈ -12), um verso sem medida e um fora de ordem
    deltas = [-12.0, -11.8, None, -12.1, 9.0, -11.9, -12.0]
    assert all(abs(o + 12) < 0.2 for o in aligner._local_shifts(deltas))


def test_deslocamento_pequeno_ou_sem_medidas_nao_mexe():
    assert aligner._local_shifts([0.7, 0.6, 0.8, 0.7]) == [0.0] * 4       # atraso normal do .lrc
    assert aligner._local_shifts([-12.0, None, None]) == [0.0] * 3         # poucas medidas
