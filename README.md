# Karaokê Local

Karaokê 100% local: busca no YouTube → baixa → separa **voz principal / backing vocals / instrumental**
→ obtém **letra sincronizada (.lrc)** → gera o **gabarito de afinação** → toca no navegador com
**tom, andamento, mixer e nota do cantor**.

## Arquitetura

```
Navegador (HTML/JS puro)                        Servidor local (FastAPI)
┌──────────────────────────────┐   HTTP   ┌─────────────────────────────────────────┐
│ Busca / Biblioteca (SSE)      │ ───────▶ │ /api/search  → yt-dlp (ytsearch)        │
│ Web Audio: 3 stems em sync    │ ◀─────── │ /api/songs   → fila (thread worker)     │
│ Letra .lrc (rAF)              │          │   1. download   yt-dlp + ffmpeg → wav   │
│ Mic → YIN → nota vs gabarito  │          │   2. separação  audio-separator (2x)    │
│ Canvas da afinação            │          │   3. letra      LRCLIB / Whisper        │
└──────────────────────────────┘          │   4. gabarito   librosa.pyin → MIDI     │
                                          │ /stems/{stem}?semitones&tempo           │
                                          │   → ffmpeg rubberband (cache em FLAC)   │
                                          └─────────────────────────────────────────┘
library/<youtube_id>/ song.json · lead.wav · backing.wav · instrumental.wav
                      lyrics.lrc · lyrics.json · pitch.json · cache/ (mixagens, tom/andamento, alinhamento)
                      (original.wav só existe até a separação terminar)
```

## Tecnologias escolhidas (e por quê)

| Função | Escolha | Alternativas |
|---|---|---|
| Busca/download | **yt-dlp** (API Python) | pytube (instável) |
| Separação | **audio-separator** com BS-Roformer + Mel-Roformer *Karaoke* (mesmos modelos do UVR/MVSEP) | Demucs `htdemucs_ft` (não separa backing vocals), Spleeter (defasado), API do MVSEP (nuvem) |
| Letra sincronizada | **LRCLIB** (API direta: sincronizada com a duração do áudio; senão a sem tempo, alinhada pela voz) | syncedlyrics (Musixmatch, NetEase) |
| Letra sem .lrc | **faster-whisper** na voz isolada | WhisperX (alinhamento por palavra) |
| Gabarito de afinação | **librosa.pyin** na voz principal | torchcrepe/CREPE (mais preciso, usa GPU) |
| Tom/andamento | **ffmpeg + rubberband** pré-renderizado e em cache | SoundTouchJS/Rubber Band WASM em tempo real |
| Servidor | **FastAPI + uvicorn** | Flask |
| Front-end | **HTML/JS puro + Web Audio API + Canvas** | React/Svelte + Vite quando crescer |

Por que pré-renderizar tom/andamento no servidor: os 3 stems tocam como `AudioBufferSourceNode`
iniciados no mesmo instante, então ficam **sincronizados por amostra** e o rubberband dá qualidade
muito superior aos pitch-shifters em JS. A troca leva alguns segundos e fica em cache.

## Instalação (Windows)

1. **ffmpeg** (obrigatório — o build "full" já inclui rubberband):
   ```powershell
   winget install Gyan.FFmpeg
   ```
   Reabra o terminal e confirme: `ffmpeg -filters | findstr rubberband`.
2. **PyTorch com CUDA** (para a RTX usar a GPU) e dependências:
   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   # por último: troca o torch CPU (vindo do PyPI) pelo build CUDA
   pip install --force-reinstall --no-deps torch==2.14.1 torchaudio --index-url https://download.pytorch.org/whl/cu130
   python -c "import torch; print(torch.cuda.is_available())"   # deve imprimir True
   ```
   A ordem importa: instalar o torch CUDA antes e o `requirements.txt` depois troca ele pelo build CPU.
   Use `cu126` em vez de `cu130` se o driver NVIDIA for anterior à série 580.
3. **deno** (o yt-dlp precisa de um runtime JS para o YouTube): `winget install DenoLand.Deno`.
   Ele trabalha junto com o pacote `yt-dlp-ejs`, que já vem no `requirements.txt` via `yt-dlp[default]`.
   Sem os dois, o download falha com "Requested format is not available".
   Sem GPU NVIDIA: troque `audio-separator[gpu]` por `audio-separator[cpu]` (fica ~5–10x mais lento).
4. Rodar:
   ```powershell
   python -m app.main
   ```
   Abra http://127.0.0.1:8000

Na primeira música os modelos (~1 GB) são baixados para `./models`.

## Na TV e pelo celular (com o PC em casa)

```powershell
winget install Cloudflare.cloudflared     # uma vez
festa.bat                                  # ou: python -m app.main --festa
```

O servidor abre um endereço HTTPS pela internet (`https://….trycloudflare.com`, muda a cada início).
No PC, o botão **📱 QR code** mostra o endereço e o QR.

- **TV**: abra o endereço no navegador da TV (ou de um Chromecast/Fire TV/notebook no HDMI). Aparece
  a biblioteca em capas (setas + OK do controle; subindo da primeira linha, ← → trocam o gênero) e o QR code. Toca um único arquivo AAC de ~5 MB por música
  (`/api/songs/{id}/mix`), então roda em aparelho fraco.
- **Celular**: quem lê o QR cai em `/celular.html`: toca na capa de uma música da biblioteca (ela
  abre na TV; com alguém cantando, pergunta se entra depois ou troca) ou busca, ouve a prévia
  (`/api/clip`) e **adiciona** uma nova, que fica pronta para depois. Abre na aba Sertanejo; "Todas" é a última. Com algo tocando,
  aparecem os controles: pausar, parar, voz guia e atraso da letra (caixa Bluetooth/TV atrasam o som).
- De fora do PC só dá para ver a biblioteca, buscar, adicionar e tocar na TV; excluir, reprocessar,
  editar letra e configurações ficam só no PC (`app/access.py`).
- O túnel gratuito não repassa SSE; os clientes caem sozinhos para consulta longa (`/api/poll`).
- Microfone ligado direto na caixa de som: funciona sem configuração (a nota fica só no PC).

## Como usar

1. Busque ou cole uma URL do YouTube → **＋**. A música entra na fila e passa por
   *Baixando → Separando faixas → Buscando letra → Alinhando palavras → Analisando voz → Pronta*.
   O nome e o artista já entram limpos ("Pink Floyd – Time (Official Audio)" vira *Time* / *Pink Floyd*)
   e o gênero segue o das outras músicas do mesmo artista; os dois podem ser corrigidos no card
   (**Editar** e o seletor de gênero).
2. Clique numa música pronta. A voz principal começa em volume 0 (modo karaokê); suba para usar como guia.
3. **Tom** (±6 semitons) e **Andamento** (70–130%) → *Aplicar*. A nota passa a ser cobrada no tom transposto.
4. **Ativar microfone** para pontuar. Use fones de ouvido.
5. Letra fora de tempo? Ajuste o *Atraso da letra* ou edite o `.lrc` no editor e salve.

## Como funciona a nota

- `pitch.json`: nota MIDI da voz principal a cada 20 ms (pYIN, só quadros com voz e energia suficiente).
- No navegador, o microfone passa por um detector **YIN** a cada quadro de animação.
- A comparação ignora a oitava (homens/mulheres podem cantar uma oitava acima/abaixo) e aceita
  ±150 ms de folga temporal. Até 1 semitom = acerto; até 2 = meio acerto.
- Nota = % dos quadros em que havia voz no gabarito e você acertou.

## Sincronia palavra-a-palavra (alinhamento forçado)

`app/aligner.py` recebe a voz isolada (`lead.wav`) e a letra (`.lrc` ou texto puro) e devolve
início/fim de **cada palavra** em `lyrics.json` (e `lyrics.words.lrc`, formato LRC "enhanced").

1. **Emissões CTC** do wav2vec2 `MMS_FA` (torchaudio): probabilidade de cada letra a cada 20 ms,
   calculadas **uma vez** para a música inteira, em blocos de 30 s na GPU (fp16).
2. **Âncoras de linha**: tempos do `.lrc`. Sem tempos (texto puro), um alinhamento global
   monotônico gera as âncoras. Ele consome a letra em ordem, então não "pula" para outro refrão.
3. **Linha a linha**: cada verso é alinhado só dentro da janela `[âncora − 1 s, próxima âncora + 1 s]`.
   O modelo nunca vê o refrão repetido, e uma linha ruim não contamina as outras.
4. **Viterbi CTC próprio** com um estado *coringa* nas bordas e entre palavras. Ele absorve
   improvisos, ad-libs e respiros com custo fixo por quadro, então só é usado quando o áudio não
   bate com a letra.
5. **Pós-processamento**:
   - *Melisma*: o CTC marca só o início da sílaba, então o fim da palavra é estendido enquanto
     houver energia vocal, até a próxima palavra (máx. 4 s).
   - *Backing vocals*: texto entre `(parênteses)` não é alinhado à voz principal. Recebe tempo
     interpolado e aparece menor/itálico.
   - *Baixa confiança*: palavra com probabilidade média < 0,08 é redistribuída entre vizinhas
     confiáveis (`interpolated`). Linha com confiança < 0,15 cai para distribuição proporcional
     no tempo do `.lrc` (`estimated`). Essas palavras aparecem com sublinhado pontilhado.

**Tempo real**: o alinhador chama `on_line(i, total, linha)` a cada verso pronto. O pipeline
publica isso no `EventBus` (thread → asyncio) e o navegador recebe via **SSE** (`GET /api/events`),
atualizando a letra enquanto o alinhamento roda. Na reprodução, o destaque **não** depende do
servidor: os tempos já estão no navegador e o `requestAnimationFrame` compara com o relógio do
`AudioContext` (precisão de ~16 ms, com compensação de latência de saída).

Editar a letra no painel ("Salvar e realinhar") refaz só essa etapa, e a música continua tocável
durante o processo. O que depende só do áudio (emissões CTC e a transcrição do Whisper) fica em
`cache/`, então do 2º alinhamento em diante leva ~1 s e não usa a GPU.

## Configuração (variáveis de ambiente)

| Variável | Padrão |
|---|---|
| `KARAOKE_HOST` / `KARAOKE_PORT` | `127.0.0.1` / `8000` |
| `KARAOKE_VOCAL_MODEL` | `model_bs_roformer_ep_317_sdr_12.9755.ckpt` |
| `KARAOKE_BV_MODEL` | `mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt` |
| `KARAOKE_WHISPER_MODEL` | `large-v3-turbo` (cabe nos 4 GB de VRAM; `small` é mais rápido e erra mais) |
| `KARAOKE_LIBRARY` | `./library` |
| `KARAOKE_DURATION_TOL` | `3` (s de diferença aceitos entre vídeo e letra do LRCLIB) |
| `KARAOKE_MAX_MINUTES` | `15` (vídeo mais longo que isso, ou ao vivo, não é baixado) |
| `KARAOKE_SEP_OVERLAP` | `2` (8 = qualidade máxima do UVR, ~4x mais lento) |
| `KARAOKE_COOKIES_BROWSER` | vazio. Use `firefox` se o YouTube pedir "confirme que não é um robô" |
| `KARAOKE_COOKIES_FILE` | vazio. Caminho de um `cookies.txt` exportado do navegador |

## Busca e duração

A busca consulta em paralelo o **YouTube Music** (aba Músicas, ou seja, as faixas "Topic"),
o YouTube comum e o **LRCLIB**.

Cada resultado recebe uma pontuação a partir de:
- tipo: faixa oficial > áudio oficial > lyric video > outro;
- relevância do título em relação à busca;
- presença do artista original;
- **duração batendo com uma letra sincronizada da base**.

Videoclipes, versões ao vivo e covers/remixes/karaokês ficam **ocultos** (um botão os mostra). Exceção:
o ao vivo do próprio artista com letra sincronizada da mesma duração aparece como oficial.
Se a sua busca já disser "ao vivo", "acústico" ou "remix", esse tipo deixa de ser penalizado.

A duração não bloqueia mais nada: a letra é escolhida depois da separação — a sincronizada do
LRCLIB com a duração do áudio (± `KARAOKE_DURATION_TOL`); senão a sem tempo, alinhada pela voz; senão
a transcrição do Whisper, que você pode trocar em **Letra**. Só vídeos acima de `KARAOKE_MAX_MINUTES`
e transmissões ao vivo são recusados, antes do download.

Qualquer música pode ser **cancelada** (na fila: na hora; em processamento: no próximo ponto
seguro) ou **excluída** a qualquer momento.

Liste os modelos disponíveis com `audio-separator --list_models`.

> **Acesso pelo celular/TV:** `KARAOKE_HOST=0.0.0.0` libera na rede local, mas navegadores só liberam o
> microfone em `localhost` ou HTTPS. Para usar o mic de outro aparelho, rode o uvicorn com certificado
> (`--ssl-keyfile/--ssl-certfile`, por exemplo gerado com `mkcert`).

## Testes

```powershell
pip install pytest
python -m pytest tests
```

Cobrem as partes puras: quem pode o quê de fora do PC (`app/access.py`), nome/artista/gênero, a
classificação da busca e o pós-processamento do alinhador. Usam uma biblioteca temporária; nunca
tocam em `library/`.

## Próximos passos sugeridos

- **Gabarito melhor**: torchcrepe na GPU + quantização em notas (estilo barras do SingStar).
- **Fila de cantores / playlist** e tela "TV" separada do painel de controle (WebSocket).
- **Vídeo de fundo**: baixar também o vídeo com yt-dlp e tocá-lo mudo atrás da letra.
- **Uso pessoal**: baixar do YouTube pode violar os Termos de Serviço; mantenha o uso privado.
