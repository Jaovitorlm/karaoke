"""Alinhamento forçado palavra-a-palavra (CTC Viterbi sobre wav2vec2 MMS_FA, na GPU).

Entrada:  lead.wav (voz principal isolada) + lyrics.lrc (ou texto puro, uma linha por verso)
Saída:    lyrics.json  {lines: [{start, end, text, conf, words: [{text, start, end, conf, kind}]}]}
          lyrics.words.lrc (LRC "enhanced": <mm:ss.xx> antes de cada palavra)

Estratégia:
 1. Emissões CTC (log-probabilidade de cada letra a cada 20 ms) da música inteira, uma única
    passada do modelo em blocos de 30 s.
 2. Âncoras de linha: um alinhamento global monotônico da letra inteira (não pode "pular" para
    outro refrão porque consome o texto em ordem). Sem tempos no .lrc, ele dá as âncoras; com
    tempos, mede o deslocamento de cada trecho e corrige os que estão fora (.lrc de outra versão).
 3. Cada linha é realinhada sozinha numa janela [início-1s, próxima linha+1s].
 4. Robustez:
    - estado "coringa" entre palavras e nas bordas: absorve improvisos, respiros e ad-libs
      (custa STAR_PENALTY por quadro, então só é usado quando o áudio não bate com a letra);
    - melisma: o CTC marca só o "pico" da sílaba; o fim da palavra é estendido enquanto houver
      voz (energia) até a próxima palavra;
    - texto entre parênteses = backing vocal (não está na voz principal): não é alinhado,
      recebe tempo interpolado e kind="backing";
    - palavras com confiança baixa são re-distribuídas entre vizinhas confiáveis
      (kind="interpolated"); linhas inteiras ruins caem para distribuição proporcional
      dentro do tempo do .lrc (kind="estimated").
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

import numpy as np

SR = 16000
HOP = 320                      # amostras por quadro do wav2vec2
FRAME = HOP / SR               # 20 ms
STAR_PENALTY = 2.5             # custo (log-prob) por quadro do coringa
PAD = 1.0                      # folga (s) da janela de cada linha
PAD_RETRY = 3.0                # folga da 2ª tentativa quando a linha sai com confiança baixa
MIN_WORD_CONF = 0.08
MIN_LINE_CONF = 0.15
MAX_MELISMA = 4.0              # extensão máxima do fim de palavra (s)
MAX_INNER_GAP = 3.0            # silêncio máximo plausível entre palavras do mesmo verso (s)
MIN_LINE_SPAN = 8.0            # janela mínima de um verso (s)
SECONDS_PER_WORD = 1.2         # janela máxima ≈ 1,2 s por palavra (cobre versos bem arrastados)
WHISPER_FALLBACK = True
WHISPER_BELOW = 0.3           # linhas com confiança abaixo disso ganham uma 2ª opinião do Whisper
MAX_WORD = 2.5                # palavra alinhada mais longa que 2,5 s + 0,25 s/letra = alinhamento ruim
RESERVE_PER_WORD = 0.25       # espaço (s) que a nota esticada deixa para cada palavra não alinhada a seguir
MIN_FILL = 0.1                # duração mínima (s) de uma palavra encaixada por interpolação
MIN_WORD = 0.08               # duração mínima (s) de qualquer palavra, se couber antes da próxima
CLOSE_CONF = 0.3              # verso com confiança >= isso é "fechado": o seguinte começa depois dele
SHIFT_MIN = 1.5               # trecho do .lrc deslocado mais que isso (s) em relação à voz é corrigido
SHIFT_CONF = 0.5              # confiança mínima de um verso no alinhamento global para medir o deslocamento
SHIFT_SPAN = 5                # versos vizinhos de cada lado na mediana do deslocamento local
NEG = -1e30

_model = None


def _vocab() -> dict[str, int]:
    """Letras que o modelo conhece: {'-': 0 (blank), 'a': 1, ...}. Não carrega o modelo."""
    import torchaudio

    return torchaudio.pipelines.MMS_FA.get_dict(star=None)


def _load():
    global _model
    if _model is None:
        import torch
        import torchaudio

        bundle = torchaudio.pipelines.MMS_FA
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = bundle.get_model(with_star=False).to(device).eval()
        _model = (model, device)
    return _model


def _cached(wav: Path, name: str) -> Path | None:
    """cache/<name> se foi gerado depois do áudio (a voz não muda entre um realinhamento e outro:
    só a letra). Sem isso, corrigir uma palavra refazia ~1 min de GPU."""
    f = wav.parent / "cache" / name
    try:
        return f if f.stat().st_mtime >= wav.stat().st_mtime else None
    except OSError:
        return None


def unload() -> None:
    """Libera o modelo da GPU (4 GB de VRAM: deixá-lo carregado atrasa a separação seguinte)."""
    global _model
    if _model is not None:
        _model = None
        import gc

        import torch
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


# ----------------------------------------------------------------------------- texto
@dataclass
class Word:
    text: str
    tokens: list[int]
    backing: bool
    start: float | None = None
    end: float | None = None
    conf: float = 0.0
    kind: str = "aligned"
    frames: tuple[int, int] | None = None


@dataclass
class Line:
    text: str
    anchor: float | None            # tempo do .lrc (s), se houver
    words: list[Word] = field(default_factory=list)
    conf: float = 0.0


def _normalize(word: str, vocab: dict[str, int]) -> list[int]:
    s = unicodedata.normalize("NFKD", word.lower().replace("’", "'"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return [vocab[c] for c in s if c in vocab and c != "-"]


def parse_lyrics(text: str, vocab: dict[str, int]) -> list[Line]:
    lines: list[Line] = []
    offset = 0.0
    for raw in text.splitlines():
        if m := re.match(r"^\[offset:\s*([+-]?\d+)\]", raw, re.I):
            offset = int(m.group(1)) / 1000
            continue
        tags = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", raw)
        body = re.sub(r"\[[^\]]*\]|<[^>]*>", "", raw).strip()
        if re.match(r"^\[[a-z]+:", raw, re.I) and not tags:
            continue                                # metadados [ar:], [ti:]...
        if not body:
            continue
        anchors = [int(a) * 60 + float(b) - offset for a, b in tags] or [None]
        for anchor in anchors:                      # linha com vários tempos = repetida
            line = Line(body, anchor)
            depth = 0
            for w in body.split():
                opens, closes = w.count("("), w.count(")")
                backing = depth > 0 or opens > 0
                depth = max(0, depth + opens - closes)
                line.words.append(Word(w, _normalize(w, vocab), backing))
            lines.append(line)
    if all(l.anchor is not None for l in lines):
        lines.sort(key=lambda l: l.anchor)
    return lines


# ----------------------------------------------------------------------------- áudio
def emissions(wav: Path) -> tuple[np.ndarray, np.ndarray]:
    """Retorna (log-probs [T, C], energia RMS [T]) a 50 quadros/s."""
    if hit := _cached(wav, "emissions.npz"):
        try:
            with np.load(hit) as z:
                return z["em"], z["rms"]
        except Exception:                     # arquivo pela metade: recalcula
            pass
    import librosa
    import torch

    model, device = _load()
    y, _ = librosa.load(wav, sr=SR, mono=True)
    chunk, pad = 30 * SR, 1 * SR
    parts = []
    for start in range(0, len(y), chunk):
        a, b = max(0, start - pad), min(len(y), start + chunk + pad)
        x = torch.from_numpy(y[a:b]).float()[None].to(device)
        with torch.inference_mode(), torch.autocast(device, dtype=torch.float16, enabled=device == "cuda"):
            e, _ = model(x)
        e = torch.log_softmax(e.float(), dim=-1)[0].cpu().numpy()
        f0 = (start - a) // HOP
        n = (min(start + chunk, len(y)) - start) // HOP
        parts.append(e[f0:f0 + n])
    em = np.concatenate(parts)
    rms = librosa.feature.rms(y=y, frame_length=2 * HOP, hop_length=HOP, center=False)[0]
    rms = np.pad(rms, (0, max(0, len(em) - len(rms))))[: len(em)]
    if device == "cuda":
        torch.cuda.empty_cache()
    out = wav.parent / "cache" / "emissions.npz"
    try:
        out.parent.mkdir(exist_ok=True)
        tmp = out.with_name("emissions.tmp.npz")
        np.savez_compressed(tmp, em=em, rms=rms)                          # ~1 MB por música
        tmp.replace(out)
    except OSError:
        pass
    return em, rms


# ----------------------------------------------------------------------------- Viterbi CTC
def viterbi(em: np.ndarray, tokens: list[int], boundaries: set[int]) -> tuple[np.ndarray, float] | None:
    """Alinha `tokens` em `em` (T, C). Estados: blank, t0, blank, t1, ..., blank (S = 2L+1).
    Blanks cujo índice j está em `boundaries` (bordas e entre palavras) também aceitam o
    coringa: emissão = max(blank, melhor letra - STAR_PENALTY).
    Retorna (estado por quadro, score médio por quadro) ou None se não couber."""
    T, L = len(em), len(tokens)
    S = 2 * L + 1
    if L == 0 or T < L + sum(tokens[i] == tokens[i - 1] for i in range(1, L)):
        return None
    tok = np.array(tokens)
    star = em[:, 1:].max(axis=1) - STAR_PENALTY
    bidx = np.array(sorted(2 * j for j in boundaries))
    skip = np.zeros(S, bool)
    skip[3::2] = tok[1:] != tok[:-1]

    def row(t: int) -> np.ndarray:
        r = np.empty(S, np.float64)
        r[1::2] = em[t, tok]
        r[0::2] = em[t, 0]
        r[bidx] = max(em[t, 0], star[t])
        return r

    score = np.full(S, NEG)
    r0 = row(0)
    score[0], score[1] = r0[0], r0[1]
    bp = np.zeros((T, S), np.int8)
    idx = np.arange(S)
    for t in range(1, T):
        p1 = np.empty(S); p1[0] = NEG; p1[1:] = score[:-1]
        p2 = np.full(S, NEG); p2[2:] = score[:-2]; p2[~skip] = NEG
        cand = np.stack([score, p1, p2])
        arg = cand.argmax(axis=0)
        score = cand[arg, idx] + row(t)
        bp[t] = arg
    s = S - 1 if score[S - 1] >= score[S - 2] else S - 2
    total = score[s]
    path = np.empty(T, np.int32)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(bp[t, s])   # int(): com NumPy 2, int8 - int estoura acima de 127
    return path, total / T


def _align_words(em: np.ndarray, words: list[Word], f_off: int) -> bool:
    """Alinha as palavras (não-backing, com tokens) dentro de em[f_off:...]. Preenche frames/conf."""
    target = [w for w in words if w.tokens and not w.backing]
    tokens, boundaries, n = [], {0}, 0
    for w in target:
        tokens += w.tokens
        n += len(w.tokens)
        boundaries.add(n)
    res = viterbi(em, tokens, boundaries)
    if res is None:
        return False
    path, _ = res
    k = 0
    for w in target:
        first, last, probs = None, None, []
        for tk in w.tokens:
            frames = np.nonzero(path == 2 * k + 1)[0]
            first = frames[0] if first is None else first
            last = frames[-1]
            probs.append(np.exp(em[frames, tk]).mean())
            k += 1
        w.frames = (f_off + int(first), f_off + int(last) + 1)
        w.conf = float(np.mean(probs))
        # letras da mesma palavra espalhadas por segundos (ex.: atravessando um solo em que a
        # voz some) = alinhamento sem sentido → trata como não alinhada (vai para interpolação)
        if (w.frames[1] - w.frames[0]) * FRAME > MAX_WORD + 0.25 * len(w.tokens):
            w.frames, w.conf = None, 0.0
    return True


# ----------------------------------------------------------------------------- pós-processamento
def _reliable(w: Word) -> bool:
    return bool(w.frames) and w.conf >= MIN_WORD_CONF and not w.backing


def _local_shifts(deltas: list[float | None]) -> list[float]:
    """Deslocamento de cada verso = mediana dos deslocamentos medidos nos vizinhos (±SHIFT_SPAN).
    Um verso sozinho discordando (refrão fora de ordem) não move nada; menos de 3 medidas = 0."""
    out = []
    for k in range(len(deltas)):
        near = [d for d in deltas[max(0, k - SHIFT_SPAN):k + SHIFT_SPAN + 1] if d is not None]
        off = float(np.median(near)) if len(near) >= 3 else 0.0
        out.append(off if abs(off) >= SHIFT_MIN else 0.0)
    return out


def _correct_anchors(em: np.ndarray, lines: list[Line]) -> int:
    """Os tempos do .lrc podem ser de outra gravação (intro mais longa, ao vivo, cópia errada no
    LRCLIB) e a janela de cada verso só procura a poucos segundos da âncora. Alinha a letra
    inteira de uma vez pelo áudio (em ordem, então não troca refrões), mede o deslocamento de
    cada verso e corrige as âncoras pelo deslocamento local. Devolve quantas âncoras mudaram."""
    words = [w for l in lines for w in l.words]
    if not _align_words(em, words, 0):
        return 0
    deltas = []
    for l in lines:
        rel = [w for w in l.words if _reliable(w)]
        conf = float(np.mean([w.conf for w in l.words if w.frames])) if rel else 0.0
        deltas.append(rel[0].frames[0] * FRAME - l.anchor if conf >= SHIFT_CONF else None)
    for w in words:
        w.frames, w.conf = None, 0.0
    moved, prev = 0, 0.0
    for l, off in zip(lines, _local_shifts(deltas)):
        if off:
            l.anchor, moved = l.anchor + off, moved + 1
        l.anchor = max(0.0, prev, l.anchor)          # mantém a ordem nas emendas entre trechos
        prev = l.anchor
    return moved


def _extend_melisma(words: list[Word], rms: np.ndarray, limit_frame: int, thr: float) -> None:
    idx = [k for k, w in enumerate(words) if _reliable(w)]
    for n, k in enumerate(idx):
        k2 = idx[n + 1] if n + 1 < len(idx) else len(words)
        nxt = words[k2].frames[0] if k2 < len(words) else limit_frame
        s, e = words[k].frames
        # As palavras sem alinhamento entre esta e a próxima confiável vão ser encaixadas nesse
        # intervalo (_fill_gaps): a nota esticada não pode ocupar tudo, senão elas ficam com 0 s.
        pending = k2 - k - 1
        reserve = min(int(RESERVE_PER_WORD * pending / FRAME), max(0, nxt - e))
        cap = min(nxt - reserve, e + int(MAX_MELISMA / FRAME), len(rms))
        while e < cap and rms[e] > thr:
            e += 1
        words[k].frames = (s, e)


def _distribute(words: list[Word], a: float, b: float, voiced: np.ndarray | None, kind: str) -> None:
    """Reparte [a, b] entre as palavras, proporcional ao tamanho, mas SÓ nos quadros com voz:
    as pausas são puladas, então o destaque não anda enquanto o cantor está calado."""
    sizes = np.array([max(1, len(w.text)) for w in words], float)
    share = np.concatenate([[0], np.cumsum(sizes) / sizes.sum()])
    f0, f1 = int(a / FRAME), max(int(a / FRAME) + 1, int(b / FRAME))
    v = voiced[f0:f1] if voiced is not None else None
    if v is None or v.sum() < 0.25 * len(v) or v.sum() < 5 * len(words):
        edges = a + (b - a) * share                    # voz pouco detectável: uniforme
        starts, ends = edges[:-1], edges[1:]
    else:
        # cum[k] = fração dos quadros com voz entre os k primeiros quadros da janela
        cum = np.concatenate([[0], np.cumsum(v)]) / v.sum()
        idx = lambda q: min(len(v), int(np.searchsorted(cum, q - 1e-9, side="left")))
        starts, ends = [], []
        for k in range(len(words)):
            s, e = idx(share[k]), idx(share[k + 1])
            while s < e - 1 and not v[s]:          # começa no 1º quadro com voz
                s += 1
            starts.append((f0 + s) * FRAME)
            ends.append((f0 + max(e, s + 1)) * FRAME)
    for w, s, e in zip(words, starts, ends):
        w.start, w.end = float(s), float(max(e, s + 0.05))
        w.kind = "backing" if w.backing else kind


def _fill_gaps(line: Line, lo: float, hi: float, voiced: np.ndarray | None = None) -> None:
    """Dá tempo às palavras sem alinhamento confiável, proporcional ao tamanho, entre âncoras."""
    ws = line.words
    for w in ws:
        if _reliable(w):
            w.start, w.end, w.kind = w.frames[0] * FRAME, w.frames[1] * FRAME, "aligned"
        else:
            w.start = w.end = None
    _fill_unset(ws, lo, hi, voiced)
    _tidy(ws)


def _fill_unset(ws: list[Word], lo: float, hi: float, voiced: np.ndarray | None,
                lead: float | None = None) -> None:
    """Encaixa as palavras sem tempo (start None) entre as vizinhas que têm. Nunca passa por cima
    da palavra seguinte: se não há espaço, tira do fim (geralmente nota esticada) da anterior."""
    i = 0
    while i < len(ws):
        if ws[i].start is not None:
            i += 1
            continue
        j = i
        while j < len(ws) and ws[j].start is None:
            j += 1
        n = j - i
        nxt = ws[j].start if j < len(ws) else None
        need = MIN_FILL * n
        if i > 0:
            a = ws[i - 1].end
        else:
            a = max(lo, (nxt if nxt is not None else hi) - 0.4 * n)
            if lead is not None and nxt is not None:   # quem chama sabe onde o verso começa
                a = min(a, lead)                       # só para começar ANTES, nunca espremer
        b = nxt if nxt is not None else min(max(hi, a), a + 0.4 * n)
        if b - a < need:
            if i > 0:                                  # cede até metade da palavra anterior
                p = ws[i - 1]
                a = min(p.end, max(p.start + 0.5 * (p.end - p.start), b - need))
                p.end = a
            elif nxt is not None:                      # antes da 1ª palavra: `lo` é só uma folga
                a = max(0.0, b - need)
            if nxt is None:                            # fim do verso: pode passar um pouco de `hi`
                b = max(b, a + need)
        _distribute(ws[i:j], a, b, voiced, "interpolated")
        i = j


def _tidy(ws: list[Word]) -> None:
    """Garante a ordem dentro do verso: inícios não voltam no tempo e palavras não se sobrepõem."""
    t = 0.0
    for w in ws:
        w.start = max(w.start, t)
        w.end = max(w.end, w.start)
        t = w.start
    for a, b in zip(ws, ws[1:]):   # o CTC marca só o "pico" de palavras curtas ("a", "I"): 20 ms
        a.end = min(max(a.end, a.start + MIN_WORD), b.start)


def _estimate_line(line: Line, lo: float, hi: float, voiced: np.ndarray | None = None) -> None:
    _distribute(line.words, lo, hi, voiced, "estimated")
    _tidy(line.words)


def _trust(line: dict) -> float:
    """Quanto dá para confiar nos tempos de um verso (para decidir quem cede num conflito)."""
    kinds = {w["kind"] for w in line["words"]}
    if kinds <= {"estimated", "backing"}:
        return 0.5
    if "whisper" in kinds:
        return 3.0
    return 1.0 + 2.0 * line["conf"] if line["conf"] >= CLOSE_CONF else 1.0


def _settle(result: list[dict]) -> None:
    """Coerência ENTRE versos (cada um foi alinhado/refinado por conta própria): os inícios nunca
    voltam no tempo e nenhum verso termina depois que o próximo começa."""
    n = len(result)
    if not n:
        return
    # 1) Quem fica onde está: a subsequência de versos com inícios em ordem de maior confiança
    #    somada. Um verso ruim fora de ordem não derruba os bons em volta dele.
    w = [_trust(l) for l in result]
    best, prev = w[:], [-1] * n
    for j in range(n):
        for i in range(j):
            if result[i]["start"] <= result[j]["start"] and best[i] + w[j] > best[j]:
                best[j], prev[j] = best[i] + w[j], i
    keep, j = set(), max(range(n), key=best.__getitem__)
    while j >= 0:
        keep.add(j)
        j = prev[j]
    # 2) Os fora de ordem (backing vocal simultâneo, verso duplicado na letra, verso que o
    #    alinhador não achou) são re-estimados no intervalo entre os vizinhos que ficaram,
    #    encostados no verso seguinte.
    i = 0
    while i < n:
        if i in keep:
            i += 1
            continue
        j = i
        while j < n and j not in keep:
            j += 1
        run = result[i:j]
        want = sum(0.6 * len(l["words"]) for l in run)
        if j < n:
            g1 = result[j]["start"]
            g0 = min(result[i - 1]["end"], g1) if i > 0 else 0.0
            if i > 0 and g1 - g0 < want:               # sem espaço: usa a "cauda" da nota anterior
                g0 = min(g0, max(result[i - 1]["words"][-1]["start"] + 0.3, g1 - want))
            g0 = max(g0, g1 - want)
        else:                                          # sem verso depois: logo após o anterior
            g0 = result[i - 1]["end"] if i > 0 else 0.0
            g1 = g0 + want
        sizes = [sum(max(1, len(x["text"])) for x in l["words"]) for l in run]
        t = g0
        for l, size in zip(run, sizes):
            span = (g1 - g0) * size / sum(sizes)
            u = t
            for x in l["words"]:
                d = span * max(1, len(x["text"])) / size
                x["start"], x["end"] = u, u + d
                x["kind"] = "backing" if x["kind"] == "backing" else "estimated"
                u += d
            t += span
            l["start"], l["end"] = l["words"][0]["start"], l["words"][-1]["end"]
        i = j
    # 3) Agora os inícios estão em ordem: quem passa do início do próximo é cortado ali.
    #    Exceção: se o próximo começa antes até da ÚLTIMA palavra deste e é menos confiável,
    #    é o começo dele que está errado — então é ele que espera este terminar.
    for a, b in zip(result, result[1:]):
        ws, cut = a["words"], b["start"]
        if cut < a["end"]:
            if cut < ws[-1]["start"] + 0.1 and _trust(a) > _trust(b):
                for x in b["words"]:
                    x["start"] = max(x["start"], a["end"])
                    x["end"] = max(x["end"], x["start"])
                b["start"], b["end"] = b["words"][0]["start"], b["words"][-1]["end"]
            elif all(x["kind"] in ("estimated", "backing") for x in ws) and a["end"] > a["start"]:
                k = (cut - a["start"]) / (a["end"] - a["start"])       # estimado: encolhe inteiro
                for x in ws:
                    x["start"] = a["start"] + (x["start"] - a["start"]) * k
                    x["end"] = a["start"] + (x["end"] - a["start"]) * k
            else:
                for x in ws:                                           # alinhado: corta a "cauda"
                    x["end"] = min(x["end"], cut)
                    x["start"] = min(x["start"], x["end"])
            a["end"] = cut
    # 4) Rede de segurança palavra a palavra (não deve mudar nada) + arredondamento.
    flat = [x for l in result for x in l["words"]]
    t = 0.0
    for x in flat:
        x["start"] = max(x["start"], t)
        x["end"] = max(x["end"], x["start"])
        t = x["start"]
    for x, y in zip(flat, flat[1:]):
        x["end"] = min(x["end"], y["start"])
    for l in result:
        for x in l["words"]:
            x["start"], x["end"] = round(x["start"], 3), round(x["end"], 3)
        l["start"], l["end"] = l["words"][0]["start"], l["words"][-1]["end"]


def _line_dict(line: Line) -> dict:
    return {
        "start": round(line.words[0].start, 3),
        "end": round(line.words[-1].end, 3),
        "text": line.text,
        "conf": round(line.conf, 3),
        "words": [{"text": w.text, "start": round(w.start, 3), "end": round(w.end, 3),
                   "conf": round(w.conf, 3), "kind": w.kind} for w in line.words],
    }


def _ts(t: float) -> str:
    m, s = divmod(max(t, 0.0), 60)
    return f"{int(m):02d}:{s:05.2f}"


def to_enhanced_lrc(lines: list[dict]) -> str:
    out = []
    for l in lines:
        words = " ".join(f"<{_ts(w['start'])}>{w['text']}" for w in l["words"])
        out.append(f"[{_ts(l['start'])}]{words} <{_ts(l['end'])}>")
    return "\n".join(out)


# ----------------------------------------------------------------------------- 2ª opinião: Whisper
def _wnorm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-z0-9']", "", "".join(c for c in s if not unicodedata.combining(c)))


def _needs_whisper(line: dict) -> bool:
    n = len(line["words"])
    bad = sum(w["kind"] in ("estimated", "interpolated") for w in line["words"])
    return n > 0 and (line["conf"] < WHISPER_BELOW or bad / n > 0.3)


DISAGREE_SECONDS = 0.8   # mediana |CTC - Whisper| acima disso: o verso está fora de tempo
SMEAR_SECONDS = 2.0      # começo do verso adiantado mais que isso pelo Whisper, com o fim batendo
MATCH_BEFORE = 5.0      # uma palavra ouvida só casa com o verso se estiver até 5 s antes dele...
MATCH_LATE = 3.5         # ...e no máximo 3,5 s depois do tempo que a palavra tem hoje


def _match_heard(result: list[dict], heard: list[tuple]) -> dict[int, dict[int, int]]:
    """Casa a letra INTEIRA com o que o Whisper ouviu: {verso: {palavra: índice em `heard`}}.
    Um alinhamento só, em ordem e um-para-um (programação dinâmica), em vez de cada verso
    procurar sozinho: assim dois versos iguais (refrão) não disputam o mesmo trecho de áudio, o
    verso seguinte nunca casa antes do anterior, e na dúvida vence a ocorrência mais próxima."""
    import bisect
    import difflib

    seq = [(i, k, t) for i, l in enumerate(result) for k, x in enumerate(l["words"])
           if x["kind"] != "backing" and (t := _wnorm(x["text"]))]
    N, M = len(seq), len(heard)
    if not N or not M:
        return {}
    starts = [h[1] for h in heard]            # o Whisper devolve em ordem de tempo
    sim: dict[tuple, float] = {}
    f = np.zeros((N + 1, M + 1))
    for a, (i, k, t) in enumerate(seq):
        line, cur = result[i], result[i]["words"][k]["start"]
        j0 = bisect.bisect_left(starts, line["start"] - MATCH_BEFORE)
        if i + 1 < len(result) and all(x["kind"] in ("estimated", "backing") for x in line["words"]):
            late = max(line["end"] + 3.0, result[i + 1]["start"])   # verso não achado: os tempos dele
        else:                                                      # são chute, vale até o próximo verso
            late = min(line["end"] + 3.0, cur + MATCH_LATE)
        j1 = bisect.bisect_right(starts, late)
        row = f[a].copy()
        for j in range(j0, j1):
            h = heard[j][0]
            if (t, h) not in sim:
                r = 1.0 if t == h else difflib.SequenceMatcher(a=t, b=h).ratio()
                sim[t, h] = 1.0 if t == h else (0.5 * r if r >= 0.6 else 0.0)   # parecida vale metade
            g = sim[t, h] - 0.02 * abs(starts[j] - cur)
            if g > 0:
                row[j + 1] = max(row[j + 1], f[a, j] + g)
        f[a + 1] = np.maximum.accumulate(row)
    out: dict[int, dict[int, int]] = {}
    a, j = N, M
    while a > 0 and j > 0:
        if f[a, j] == f[a, j - 1]:
            j -= 1
        elif f[a, j] == f[a - 1, j]:
            a -= 1
        else:
            i, k, _ = seq[a - 1]
            out.setdefault(i, {})[k] = j - 1
            a, j = a - 1, j - 1
    return out


def _disagrees(line: dict, pairs: dict[int, int], heard: list[tuple]) -> bool:
    """Os tempos do verso batem com as MESMAS palavras ouvidas pelo Whisper?"""
    diffs = [abs(line["words"][k]["start"] - heard[n][1]) for k, n in sorted(pairs.items())
             if len(heard[n][0]) >= 3]
    if len(diffs) < 2 or sorted(diffs)[len(diffs) // 2] <= DISAGREE_SECONDS:
        return False
    # Fim do verso batendo + começo MUITO diferente = foi o Whisper que errou o começo: ele cola
    # as 1ªs palavras da frase no que veio antes (uma fala, o fim do verso anterior) e a palavra
    # seguinte fica "durando" segundos. Diferença pequena no começo (~1 s) não entra aqui: nesses
    # casos, conferindo com letras sincronizadas à mão, quem acerta o início é o Whisper.
    return not (diffs[-1] <= DISAGREE_SECONDS and diffs[0] > SMEAR_SECONDS)


def _audio_seconds(wav: Path) -> float:
    import librosa

    return float(librosa.get_duration(path=wav))


def _whisper_words(wav: Path) -> list[tuple]:
    """Palavras ouvidas pelo Whisper na música INTEIRA: [(texto normalizado, início, fim, prob)].
    Uma transcrição só: com trechos curtos o Whisper fica sem contexto e erra (testado: em 10 s
    ouviu só 1 palavra; com contexto ouviu o verso todo, nos tempos certos)."""
    from .config import WHISPER_MODEL

    if hit := _cached(wav, "whisper_words.json"):
        try:
            saved = json.loads(hit.read_text(encoding="utf-8"))
            if saved.get("model") == WHISPER_MODEL:
                return [tuple(w) for w in saved["words"]]
        except (OSError, ValueError, KeyError):
            pass
    import librosa
    from faster_whisper import WhisperModel

    y, _ = librosa.load(wav, sr=SR, mono=True)

    def transcribe(device: str, compute: str) -> list[tuple]:
        model = WhisperModel(WHISPER_MODEL, device=device, compute_type=compute)
        segs, _ = model.transcribe(y, word_timestamps=True, condition_on_previous_text=False,
                                   vad_filter=True, beam_size=5)
        return [(_wnorm(w.word), float(w.start), float(w.end), float(w.probability))
                for s in segs for w in (s.words or []) if _wnorm(w.word)]

    try:
        words = transcribe("cuda", "float16")
    except Exception as e:                    # bem mais lento: fica registrado o motivo
        print(f"[aligner] Whisper falhou na GPU ({type(e).__name__}: {e}); transcrevendo na CPU")
        words = transcribe("cpu", "int8")
    out = wav.parent / "cache" / "whisper_words.json"
    try:
        out.parent.mkdir(exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps({"model": WHISPER_MODEL, "words": words}), encoding="utf-8")
        tmp.replace(out)
    except OSError:
        pass
    return words


def heard_words(song_dir: Path) -> list[tuple]:
    """Palavras ouvidas na música, se já estiverem em cache (o align sempre deixa); senão []."""
    return _whisper_words(song_dir / "lead.wav") if _cached(song_dir / "lead.wav", "whisper_words.json") else []


def whisper_refine(song_dir: Path, result: list[dict], vmask: np.ndarray, on_line=None) -> int:
    """2ª opinião: o Whisper transcreve a música e as palavras ouvidas que casam com a letra dão
    os tempos dos versos que o CTC não reconheceu ou pôs fora de tempo. Devolve quantos mudaram."""
    heard = _whisper_words(song_dir / "lead.wav")
    total = _audio_seconds(song_dir / "lead.wav")
    pairs = _match_heard(result, heard)

    # Alvos: linhas que o CTC não reconheceu E linhas em que ele DISCORDA do Whisper. A confiança
    # do CTC não denuncia esse 2º caso (gravação ao vivo: versos inteiros 2-3 s atrasados com
    # confiança "boa"); comparando com o que o Whisper ouviu, aparece.
    improved = 0
    for i, line in enumerate(result):
        match = pairs.get(i, {})
        if not (_needs_whisper(line) or _disagrees(line, match, heard)):
            continue
        sung = sum(x["kind"] != "backing" and bool(_wnorm(x["text"])) for x in line["words"])
        if match:    # palavra casada a mais de MAX_INNER_GAP das outras é de outro trecho (um "o"
            ks = sorted(match)          # solto 13 s antes do verso): fica só o maior grupo contínuo
            groups = [[ks[0]]]
            for k in ks[1:]:
                far = heard[match[k]][1] - heard[match[groups[-1][-1]]][2] > MAX_INNER_GAP
                groups.append([k]) if far else groups[-1].append(k)
            match = {k: match[k] for k in max(groups, key=len)}
        # O Whisper não pode pôr este verso por cima das palavras de um verso anterior confiável
        # (é o mesmo erro de "colar o começo no que veio antes"). Se o CTC deste verso é bom,
        # fica o CTC; senão, as palavras que invadem ficam sem par e são interpoladas.
        if i and match and _trust(result[i - 1]) >= 1.0 + 2.0 * CLOSE_CONF:
            cut = result[i - 1]["words"][-1]["start"]
            early = [k for k in match if heard[match[k]][1] < cut]
            if early and line["conf"] >= CLOSE_CONF and not _needs_whisper(line):
                continue
            for k in early:
                del match[k]
        if not match or len(match) < max(min(2, sung), 0.5 * sung):
            continue                         # Whisper também não ouviu direito: mantém o que tinha
        if sung == 1 and heard[next(iter(match.values()))][3] < 0.5:
            continue                         # verso de 1 palavra: só com o Whisper seguro dela
        words = [Word(x["text"], [1], x["kind"] == "backing") for x in line["words"]]
        for k, n in match.items():
            _, s, e, p = heard[n]
            words[k].start, words[k].end, words[k].conf, words[k].kind = s, max(e, s + 0.05), p, "whisper"
        # palavras sem par: entre as vizinhas, onde há voz (sem invadir o verso anterior)
        lo = max(line["start"] - 3.0, result[i - 1]["end"] if i else 0.0)
        # O Whisper costuma errar justamente as 1ªs palavras do verso (ou só ouvir o final). Se a
        # letra tem tempo de linha, é ele que diz onde o verso começa — limitado a um ritmo
        # plausível até a 1ª palavra casada — em vez de espremer tudo logo antes dela.
        lead, k0 = None, min(match)
        if line.get("anchor") is not None and k0 > 0:
            t1 = words[k0].start
            lead = max(lo, min(max(line["anchor"], t1 - SECONDS_PER_WORD * k0), t1 - MIN_FILL * k0))
        _fill_unset(words, lo, min(total, line["end"] + 3.0), vmask, lead)
        _tidy(words)
        ln = Line(line["text"], line["start"], words, float(np.mean([heard[n][3] for n in match.values()])))
        result[i] = {**_line_dict(ln), "anchor": line.get("anchor")}
        improved += 1
        if on_line:
            on_line(i, len(result), result[i])
    return improved


# ----------------------------------------------------------------------------- orquestração
def align(song_dir: Path, on_line: Callable[[int, int, dict], None] | None = None) -> dict:
    """Alinha lyrics.lrc com lead.wav. `on_line(i, total, line_dict)` é chamado a cada linha pronta
    (roda na thread do worker; quem publica para a interface é o callback)."""
    vocab = _vocab()
    lines = [l for l in parse_lyrics((song_dir / "lyrics.lrc").read_text(encoding="utf-8"), vocab) if l.words]
    em, rms = emissions(song_dir / "lead.wav")
    T = len(em)
    dur = T * FRAME
    voiced = rms[rms > 1e-4]
    thr = 0.15 * np.percentile(voiced, 95) if len(voiced) else 1.0
    vmask = rms > thr                         # quadros em que a voz principal está soando

    # 2) âncoras: sem tempos no .lrc → alinhamento global monotônico
    timed = not any(l.anchor is None for l in lines)      # a letra veio com tempos de linha?
    if not timed:
        all_words = [w for l in lines for w in l.words]
        if _align_words(em, all_words, 0):
            for l in lines:
                fr = [w.frames for w in l.words if w.frames]
                l.anchor = fr[0][0] * FRAME if fr else None
        last = 0.0
        for l in lines:                       # linhas sem nada alinhável herdam a anterior
            l.anchor = last if l.anchor is None else l.anchor
            last = l.anchor
        for w in all_words:
            w.frames, w.conf = None, 0.0
    elif n := _correct_anchors(em, lines):
        print(f"[aligner] {n} verso(s) do .lrc fora de tempo; âncoras corrigidas pelo áudio")

    # 3) linha a linha, com as linhas vizinhas como CONTEXTO: o texto de i-1, i e i+1 é alinhado
    #    junto e só as palavras da linha i são aproveitadas. Assim um refrão repetido na linha
    #    seguinte não consegue "roubar" o áudio, porque o texto da vizinha também precisa caber.
    def end_of(k: int) -> float:
        # Fim plausível da linha k: a próxima âncora, mas nunca muito além do tamanho do verso
        # (antes de um solo/intro a próxima linha pode estar a 1 min: a janela não pode ir até lá).
        cap = lines[k].anchor + max(MIN_LINE_SPAN, SECONDS_PER_WORD * len(lines[k].words))
        nxt = lines[k + 1].anchor if k + 1 < len(lines) else dur
        return min(dur, nxt, cap)

    # Versos "fechados": quando um verso sai com boa confiança, o áudio até o fim dele está
    # gasto — o verso seguinte só pode começar depois (`floor`) e não precisa mais do anterior
    # como contexto. Sem isso, dois versos iguais em sequência (refrão, ou repetição inventada
    # pela transcrição) pegavam o MESMO trecho de áudio, cada um na sua passada.
    result = []
    floor, prev_closed = 0, False             # floor em quadros
    for i, line in enumerate(lines):
        nxt = end_of(i)
        after = lines[i + 1].anchor if i + 1 < len(lines) else dur     # próxima âncora, sem teto
        first, last = (i if prev_closed else max(0, i - 1)), min(len(lines) - 1, i + 1)

        def attempt(lo: float, hi: float, k0: int, k1: int) -> tuple:
            """Alinha o verso i (com os versos k0..k1 de contexto) na janela [lo, hi]."""
            f0, f1 = int(lo / FRAME), int(hi / FRAME)
            for w in line.words:
                w.frames, w.conf = None, 0.0
            ctx = ([replace(w) for k in range(k0, i) for w in lines[k].words] + line.words
                   + [replace(w) for k in range(i + 1, k1 + 1) for w in lines[k].words])
            ok = _align_words(em[f0:f1], ctx, f0)
            fr = [w.frames for w in line.words if w.frames]
            conf = float(np.mean([w.conf for w in line.words if w.frames])) if ok and fr else 0.0
            # Buraco grande dentro de um verso + confiança média baixa = o modelo "pulou" para
            # outro trecho (comum em improviso). Melhor estimar do que mostrar errado.
            gap = max((y[0] - x[1] for x, y in zip(fr, fr[1:])), default=0) * FRAME
            ok = ok and not (gap > MAX_INNER_GAP and conf < 0.5)
            # Verso bom, mas com palavra(s) soltas a segundos do resto (um "É" preso no fim do
            # verso anterior): fica o grupo maior; as soltas são interpoladas junto dele. Vale
            # quando há SILÊNCIO no intervalo (com voz pode ser nota esticada) ou quando a solta
            # é uma única palavrinha de 1-2 letras na ponta do verso — essa casa com qualquer som.
            al = [w for w in line.words if w.frames]

            def stray(n: int) -> bool:
                x, y = al[n], al[n + 1]
                if (y.frames[0] - x.frames[1]) * FRAME <= MAX_INNER_GAP:
                    return False
                tiny = (n == 0 and len(x.tokens) <= 2) or (n == len(al) - 2 and len(y.tokens) <= 2)
                return tiny or vmask[x.frames[1]:y.frames[0]].mean() < 0.5

            cuts = [n + 1 for n in range(len(al) - 1) if stray(n)]
            if ok and cuts:
                bounds = [0, *cuts, len(al)]
                groups = [al[a:b] for a, b in zip(bounds, bounds[1:])]
                keep = {id(w) for w in max(groups, key=lambda g: sum(len(w.tokens) for w in g))}
                for w in al:
                    if id(w) not in keep:
                        w.frames, w.conf = None, 0.0
                conf = float(np.mean([w.conf for w in line.words if w.frames]))
            return (ok and conf >= MIN_LINE_CONF, conf, ok, lo, hi, f1,
                    [(w.frames, w.conf) for w in line.words])

        best = None
        for pad in (PAD, PAD_RETRY):          # 2ª tentativa só se a 1ª ficou ruim (âncora deslocada)
            lo = max(lines[max(0, i - 1)].anchor - pad, floor * FRAME, 0.0)
            hi = min(dur, max(end_of(last), line.anchor + 1.0, lo + 2.0) + pad)
            t = attempt(lo, hi, first, last)
            if best is None or t[:2] > best[:2]:
                best = t
            if t[0]:
                break
        # 3ª tentativa: o verso não está perto da âncora dele, mas há áudio sobrando até a próxima
        # (âncora errada antes de um trecho instrumental, verso repetido que a letra não traz...).
        # Procura o verso sozinho em todo esse intervalo; só vale com confiança de verso "fechado".
        if not best[0] and after > best[4] + 1.0:
            t = attempt(max(line.anchor - PAD_RETRY, floor * FRAME, 0.0), min(dur, after), i, i)
            if t[0] and t[1] >= CLOSE_CONF:
                best, nxt = t, after
        _, line.conf, ok, lo, hi, f1, saved = best
        for w, (fr, c) in zip(line.words, saved):
            w.frames, w.conf = fr, c
        ends = [w.frames[1] for w in line.words if _reliable(w)]     # fim CTC, antes de esticar
        prev_closed = bool(ok and ends and line.conf >= CLOSE_CONF)
        if ok and ends and line.conf >= MIN_LINE_CONF:
            # a última palavra pode esticar no máximo até pouco depois da âncora da próxima linha
            _extend_melisma(line.words, rms, min(f1, int((nxt + 0.3) / FRAME)), thr)
            # lacunas limitadas à própria linha (a janela lo..hi inclui as vizinhas de contexto)
            _fill_gaps(line, max(lo, line.anchor - PAD), min(hi, nxt + 0.3), vmask)
        else:
            est = max(line.anchor, floor * FRAME)     # nunca por cima de um verso já fechado
            _estimate_line(line, est, max(est + 0.5, min(nxt, dur) - 0.3), vmask)
        if prev_closed:
            floor = max(floor, ends[-1])
        d = _line_dict(line)
        d["anchor"] = line.anchor if timed else None      # uso interno (whisper_refine); não é salvo
        result.append(d)
        if on_line:
            on_line(i, len(lines), d)

    # 4) 2ª opinião do Whisper nas linhas que o CTC não reconheceu. Libera o CTC da GPU antes
    #    (4 GB de VRAM não comportam os dois); as linhas melhoradas são reenviadas via on_line.
    if WHISPER_FALLBACK and result:                  # sempre: também detecta versos fora de tempo
        unload()
        try:
            n = whisper_refine(song_dir, result, vmask, on_line)
            print(f"[aligner] Whisper melhorou {n} linha(s)")
        except Exception as e:                # sem Whisper: fica o resultado do CTC
            print(f"[aligner] fallback do Whisper falhou: {e}")

    _settle(result)   # coerência entre versos (ordem, sem sobreposição)
    for l in result:
        l.pop("anchor", None)

    data = {"version": 1, "model": "torchaudio MMS_FA", "created": time.time(), "lines": result}
    (song_dir / "lyrics.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (song_dir / "lyrics.words.lrc").write_text(to_enhanced_lrc(result), encoding="utf-8")
    return data
