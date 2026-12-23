// Karaokê local — front-end sem build (Web Audio API + Canvas + SSE)
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const STEMS = ["lead", "backing", "instrumental"];
// api, esc, textos de estado etc. vêm de common.js (os mesmos da TV e do celular).
const { api, esc, clamp, fmtTime, STATUS, parseLrc, LyricsStage } = window.K;
const ACTIVE = new Set(K.ACTIVE);
const KIND = {
  track: ["Faixa oficial", "best"], artist_channel: ["Canal do artista", "best"], official_audio: ["Áudio oficial", "best"], lyric_video: ["Lyric video", ""],
  unknown: ["Outro upload", ""], live: ["Ao vivo", "warn"], video: ["Videoclipe", "bad"], other_version: ["Cover / remix / karaokê", "bad"],
};

const store = {   // preferências locais (podem não existir em janela anônima)
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

/* ============================ Motor de áudio ============================ */
// 3 stems como AudioBufferSourceNode iniciados no mesmo instante → sincronia por amostra.
class Engine {
  ctx = null; buffers = {}; gains = {}; sources = [];
  offset = 0; startAt = 0; playing = false; tempo = 1; onEnded = null;

  ensureCtx() {
    if (!this.ctx) {
      this.ctx = new AudioContext({ latencyHint: "playback" });
      for (const s of STEMS) {
        this.gains[s] = this.ctx.createGain();
        this.gains[s].connect(this.ctx.destination);
      }
      this.ctx.onstatechange = () => this.onState?.(this.ctx.state);
    }
    return this.ctx;
  }
  // Se o Windows interromper a saída de áudio (ex.: ao abrir o microfone, fone Bluetooth trocando
  // para "headset", troca de dispositivo), o relógio do contexto congela. Recria tudo na mesma posição.
  _lastCtxTime = 0; _stallSince = 0;
  watchdog() {
    if (!this.playing || !this.ctx) return;
    if (this.ctx.state !== "running") { this.ctx.resume(); }
    const now = performance.now(), ct = this.ctx.currentTime;
    if (ct !== this._lastCtxTime) { this._lastCtxTime = ct; this._stallSince = now; return; }
    if (now - this._stallSince > 800) {
      this._stallSince = now;
      this.recover();
    }
  }
  async recover() {
    const pos = this.audioTime(), wasPlaying = this.playing;
    this.pause();
    this.offset = pos;
    const old = this.ctx;
    this.ctx = null;
    this.ensureCtx();
    this.onRecreate?.(this.ctx);          // reaplica volumes e reconecta o microfone
    try { await old.close(); } catch {}
    if (wasPlaying) this.play();
  }
  async load(songId, semitones, tempo) {
    const ctx = this.ensureCtx();
    const decoded = await Promise.all(STEMS.map(async (s) => {
      const r = await fetch(`/api/songs/${songId}/stems/${s}?semitones=${semitones}&tempo=${tempo}`);
      if (!r.ok) throw new Error(await r.text());
      return ctx.decodeAudioData(await r.arrayBuffer());
    }));
    STEMS.forEach((s, i) => (this.buffers[s] = decoded[i]));
    this.tempo = tempo;
  }
  get audioDuration() { return this.buffers.instrumental?.duration || 0; }
  get duration() { return this.audioDuration * this.tempo; }   // segundos da música original
  audioTime() { return this.playing ? this.offset + this.ctx.currentTime - this.startAt : this.offset; }
  songTime() {
    const lat = this.playing ? (this.ctx.outputLatency || this.ctx.baseLatency || 0) : 0;
    return Math.max(0, (this.audioTime() - lat) * this.tempo);
  }
  play() {
    if (this.playing || !this.audioDuration) return;
    this.ctx.resume();
    if (this.offset >= this.audioDuration - 0.05) this.offset = 0;
    const when = this.ctx.currentTime + 0.05;
    this.sources = STEMS.map((s) => {
      const src = this.ctx.createBufferSource();
      src.buffer = this.buffers[s];
      src.connect(this.gains[s]);
      src.start(when, this.offset);
      return src;
    });
    this.sources[0].onended = () => {
      if (this.playing && this.audioTime() >= this.audioDuration - 0.1) { this.pause(true); this.onEnded?.(); }
    };
    this.startAt = when;
    this.playing = true;
  }
  pause(ended = false) {
    if (!this.playing) return;
    this.offset = ended ? this.audioDuration : this.audioTime();
    this.playing = false;
    this.sources.forEach((s) => { s.onended = null; try { s.stop(); } catch {} });
    this.sources = [];
  }
  seek(songSeconds) {
    const was = this.playing;
    this.pause();
    this.offset = clamp(songSeconds / this.tempo, 0, this.audioDuration);
    if (was) this.play();
  }
  setGain(stem, v) { this.ensureCtx(); this.gains[stem].gain.setTargetAtTime(v, this.ctx.currentTime, 0.015); }
  peaks(n) {   // forma de onda (soma das faixas) para a linha do tempo
    const out = new Float32Array(n);
    for (const s of STEMS) {
      const b = this.buffers[s];
      if (!b) continue;
      const d = b.getChannelData(0), step = Math.floor(d.length / n);
      for (let i = 0; i < n; i++) {
        let m = 0;
        for (let j = i * step, e = j + step; j < e; j += 16) m = Math.max(m, Math.abs(d[j]));
        out[i] += m;
      }
    }
    const max = Math.max(...out) || 1;
    return out.map((v) => v / max);
  }
}

/* ============================ Letras ============================ */
// parseLrc e o palco (LyricsStage) ficam em common.js: a TV usa os mesmos.

/* ============================ Microfone ============================ */
// YIN sobre o sinal decimado para ~12 kHz: ~16x menos contas que na taxa cheia.
function detectPitch(raw, sr) {
  const k = Math.max(1, Math.floor(sr / 12000)), n = Math.floor(raw.length / k), fs = sr / k;
  const buf = new Float32Array(n);
  let energy = 0;
  for (let i = 0; i < n; i++) {
    let s = 0;
    for (let j = 0; j < k; j++) s += raw[i * k + j];
    buf[i] = s / k;
    energy += buf[i] * buf[i];
  }
  const rms = Math.sqrt(energy / n);
  if (rms < 0.004) return { hz: null, rms };
  const half = n >> 1, d = new Float32Array(half);
  for (let tau = 1; tau < half; tau++) {
    let s = 0;
    for (let i = 0; i < half; i++) { const x = buf[i] - buf[i + tau]; s += x * x; }
    d[tau] = s;
  }
  d[0] = 1;
  let run = 0;
  for (let tau = 1; tau < half; tau++) { run += d[tau]; d[tau] = (d[tau] * tau) / (run || 1); }
  const minTau = Math.max(2, Math.floor(fs / 1000)), maxTau = Math.min(half - 2, Math.floor(fs / 70));
  for (let tau = minTau; tau < maxTau; tau++) {
    if (d[tau] < 0.12) {
      while (tau + 1 < maxTau && d[tau + 1] < d[tau]) tau++;
      const a = d[tau - 1], b = d[tau], c = d[tau + 1];
      const shift = (a - c) / (2 * (a - 2 * b + c) || 1);
      return { hz: fs / (tau + clamp(shift, -1, 1)), rms };
    }
  }
  return { hz: null, rms };
}
const hzToMidi = (hz) => 69 + 12 * Math.log2(hz / 440);
const foldTo = (m, target) => m + 12 * Math.round((target - m) / 12);   // mesma nota, oitava mais próxima
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s[s.length >> 1]; };

// O mic usa o MESMO AudioContext da música: um segundo contexto abriria outro fluxo de saída
// na placa, e no Windows isso pode interromper a reprodução. O analyser não vai para a saída.
class Mic {
  ctx = null; stream = null; analyser = null; buf = null; hist = []; level = 0; ownCtx = false; latency = 0;
  get on() { return !!this.stream; }
  async start(ctx, deviceId, echo) {
    this.stop();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        deviceId: deviceId ? { exact: deviceId } : undefined,
        echoCancellation: echo, noiseSuppression: false, autoGainControl: false, channelCount: 1,
      },
    });
    this.attach(ctx);
  }
  attach(ctx) {               // (re)conecta o stream a um contexto — também após recuperar o áudio
    if (!this.stream) return;
    this.source?.disconnect();
    try {
      this.ctx = ctx;
      this.source = ctx.createMediaStreamSource(this.stream);
      this.ownCtx = false;
    } catch {                 // Firefox recusa taxas diferentes: aí sim usa um contexto só de entrada
      this.ctx = new AudioContext({ sampleRate: this.stream.getAudioTracks()[0].getSettings().sampleRate });
      this.source = this.ctx.createMediaStreamSource(this.stream);
      this.ownCtx = true;
    }
    this.analyser = this.ctx.createAnalyser();
    // ~43 ms de janela em qualquer taxa: com 2048 fixo, uma placa a 96/192 kHz ficava com janela
    // curta demais para notas graves (o YIN precisa de 2 períodos: a 192 kHz só pegava > 190 Hz).
    const sr = this.ctx.sampleRate;
    this.analyser.fftSize = Math.min(32768, 2048 * 2 ** Math.max(0, Math.ceil(Math.log2(sr / 48000))));
    this.buf = new Float32Array(this.analyser.fftSize);
    this.source.connect(this.analyser);
    this.hist = [];
    // Atraso entre cantar e a nota sair de read(): captura + meia janela de análise + a mediana
    // de 5 quadros. O que foi medido "agora" foi cantado esse tanto antes.
    const cap = this.stream.getAudioTracks()[0]?.getSettings?.().latency;
    this.latency = (Number.isFinite(cap) ? cap : 0.02) + this.analyser.fftSize / 2 / sr + 0.03;
  }
  stop() {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.source?.disconnect();
    if (this.ownCtx) this.ctx?.close();
    this.stream = this.analyser = this.source = null;
    this.level = 0;
  }
  // Nota MIDI suavizada (mediana dos últimos 5 quadros; precisa de ≥3 com voz) ou null.
  read() {
    if (!this.analyser) return null;
    this.analyser.getFloatTimeDomainData(this.buf);
    const { hz, rms } = detectPitch(this.buf, this.ctx.sampleRate);
    this.level = rms;
    this.hist.push(hz ? hzToMidi(hz) : null);
    if (this.hist.length > 5) this.hist.shift();
    const voiced = this.hist.filter((m) => m != null);
    if (voiced.length < 3 || this.hist[this.hist.length - 1] == null) return null;
    return median(voiced);
  }
}

/* ============================ Pontuação ============================ */
class Scorer {
  ref = null; hop = 0.02; semitones = 0; trail = []; hits = 0; total = 0; lo = 48; hi = 76;
  canvas = $("#pitch-canvas"); g = this.canvas.getContext("2d");
  setRef(data) {      // data = null: música sem gabarito (não herda o da música anterior)
    this.ref = data?.midi ?? null; this.hop = data?.hop ?? 0.02;
    const v = (this.ref || []).filter((m) => m != null).sort((a, b) => a - b);
    if (v.length) { this.lo = v[Math.floor(v.length * 0.02)] - 3; this.hi = v[Math.floor(v.length * 0.98)] + 3; }
    else { this.lo = 48; this.hi = 76; }
    this.reset();
  }
  reset() { this.hits = 0; this.total = 0; this.trail = []; }
  // Acertar 85% das notas já é nota máxima (ninguém repete o cantor nota por nota); abaixo disso
  // cai na mesma proporção: 68% de acerto = 80, 42,5% = 50.
  get score() { return this.total > 20 ? Math.min(100, Math.round((100 * this.hits) / this.total / 0.85)) : null; }
  refAt(t) { const m = this.ref?.[Math.round(t / this.hop)]; return m == null ? null : m + this.semitones; }
  tick(t, sung) {
    if (!this.ref) return;
    let best = null, refHere = null;
    for (let dt = -0.15; dt <= 0.15; dt += this.hop) {   // folga temporal de ±150 ms
      const r = this.refAt(t + dt);
      if (r == null) continue;
      refHere ??= r;
      if (sung != null) {
        const diff = Math.abs(foldTo(sung, r) - r);
        if (best == null || diff < best) best = diff;
      }
    }
    if (refHere != null) {
      this.total++;
      if (best != null) this.hits += best <= 1 ? 1 : best <= 2 ? 0.5 : 0;
    }
    // hit: true = acertou, false = errou, null = não há nota de referência aqui (não é erro)
    if (sung != null) this.trail.push({ t, m: foldTo(sung, refHere ?? (this.lo + this.hi) / 2 + this.semitones), hit: best == null ? null : best <= 1 });
  }
  draw(t) {
    const c = this.canvas, g = this.g, dpr = devicePixelRatio || 1;
    const W = (c.width = c.clientWidth * dpr), H = (c.height = c.clientHeight * dpr);
    const past = 3, future = 5, span = past + future;
    const lo = this.lo + this.semitones, hi = this.hi + this.semitones;
    const x = (tt) => ((tt - t + past) / span) * W;
    const y = (m) => H - ((m - lo) / (hi - lo)) * H;
    g.clearRect(0, 0, W, H);
    g.fillStyle = "rgba(0,0,0,.35)"; g.fillRect(0, 0, W, H);
    if (this.ref) {
      g.strokeStyle = "rgba(255,255,255,.55)"; g.lineWidth = 6 * dpr; g.lineCap = "round";
      g.beginPath();
      let pen = false;
      const i0 = Math.max(0, Math.floor((t - past) / this.hop)), i1 = Math.ceil((t + future) / this.hop);
      for (let i = i0; i <= i1 && i < this.ref.length; i++) {
        const m = this.ref[i];
        if (m == null) { pen = false; continue; }
        pen ? g.lineTo(x(i * this.hop), y(m + this.semitones)) : g.moveTo(x(i * this.hop), y(m + this.semitones));
        pen = true;
      }
      g.stroke();
    }
    this.trail = this.trail.filter((p) => p.t > t - past - 0.5 && p.t <= t + 0.1);
    for (const p of this.trail) {
      g.fillStyle = p.hit == null ? "rgba(255,255,255,.45)" : p.hit ? "#5be3a8" : "#ff7a7a";
      g.beginPath(); g.arc(x(p.t), y(p.m), 3 * dpr, 0, 7); g.fill();
    }
    g.fillStyle = "#7db4ff"; g.fillRect(x(t), 0, 2 * dpr, H);
  }
}

/* ============================ Estado ============================ */
const engine = new Engine();
const stage = new LyricsStage($("#stage"), $("#viewport"), $("#lines"), $("#ball"));
stage.emptyText = "Sem letra ainda — clique em “Escolher letra” abaixo.";
const scorer = new Scorer();
const mic = new Mic();
let current = null;
let fx = { semitones: 0, tempo: 1 };
let offset = 0;                 // atraso da letra (s), por música
let lastResults = [], showHidden = false;
const mix = {
  instrumental: { vol: 1, mute: false, solo: false },
  lead: { vol: 1, mute: true, solo: false },      // modo karaokê: voz principal mutada
  backing: { vol: 0.8, mute: false, solo: false },
};
let originalMode = false;

/* ============================ Biblioteca ============================ */
// Progresso do processamento: etapa, posição na fila do MVSEP e previsão de quando fica pronta.
// A previsão vem do servidor (tempo medido de cada etapa + espera informada pelo MVSEP).
const progressLabel = (s) => K.describe(s);
function updateProgress(ev) {
  const li = $(`#library li[data-id="${CSS.escape(ev.id)}"]`);
  if (!li) return;
  const bar = li.querySelector(".prog .bar i"), lab = li.querySelector(".prog .pct");
  if (!bar) return refreshLibrary();          // card ainda sem barra (mudou de estado)
  if (ev.progress != null) {
    bar.parentElement.classList.remove("indet");
    bar.style.width = `${(ev.progress * 100).toFixed(1)}%`;
  }
  Object.assign(songsById[ev.id] || {}, ev);
  lab.textContent = progressLabel(songsById[ev.id] || ev);
}
let songsById = {};
let genreTab = null;       // null = Todas; "" = sem gênero
const GENRES = ["Sertanejo", "Rock", "Pop", "MPB", "Rap", "Pagode", "Samba", "Forró", "Funk", "Eletrônica", "Gospel", "Reggae"];
$("#genre-tabs").addEventListener("click", (e) => {
  const g = e.target.dataset.g;
  if (g == null) return;
  genreTab = g === "*" ? null : g;
  refreshLibrary();
});
// trocar o gênero de uma música (corrige o palpite automático)
$("#library").addEventListener("change", async (e) => {
  if (!e.target.classList.contains("genre")) return;
  const id = e.target.closest("li[data-id]").dataset.id;
  let g = e.target.value;
  if (g === "+") {          // gênero novo: o select vira um campo de texto
    const input = document.createElement("input");
    input.className = "genre"; input.placeholder = "nome do gênero"; input.maxLength = 30;
    e.target.replaceWith(input);
    input.focus();
    const done = async () => {
      if (input.value.trim()) await setGenre(id, input.value.trim());
      refreshLibrary();
    };
    input.addEventListener("keydown", (k) => { if (k.key === "Enter") input.blur(); if (k.key === "Escape") { input.value = ""; input.blur(); } });
    input.addEventListener("blur", done, { once: true });
    return;
  }
  await setGenre(id, g);
  refreshLibrary();
});
const setGenre = (id, genre) => api(`/api/songs/${id}/genre`, {
  method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ genre }) });
// clicar no seletor não abre a música
$("#library").addEventListener("click", (e) => { if (e.target.closest(".genre")) e.stopPropagation(); }, true);
async function refreshLibrary() {
  const songs = await api("/api/songs").catch(() => []);
  songsById = Object.fromEntries(songs.map((s) => [s.id, s]));
  // abas de gênero (a aba escolhida some se a última música dela mudar de gênero)
  if (genreTab != null && !songs.some((s) => (s.genre || "") === genreTab)) genreTab = null;
  $("#genre-tabs").innerHTML = K.genreTabs(songs, genreTab);
  $("#lib-count").textContent = songs.length ? `${songs.length} ${songs.length > 1 ? "músicas" : "música"}` : "";
  const known = [...new Set([...K.genres(songs).filter(Boolean), ...GENRES])];
  $("#library").innerHTML = songs.filter((s) => K.inGenre(s, genreTab)).map((s) => {
    const busy = ACTIVE.has(s.status);
    const q = s.lyrics_source === "whisper" ? s.lyrics_quality : null;
    const tag = s.status === "ready"
      ? (s.needs_lyrics ? `<span class="tag warn">Pronta · sem letra (clique em Letra)</span>`
        : q && !q.ok ? `<span class="tag warn" title="${esc(q.label)}">Pronta · transcrição ${q.score}% — revise a letra</span>`
        : `<span class="tag good">Pronta${q ? ` · transcrição ${q.score}%` : ""}</span>`)
      : `<span class="tag ${busy ? "busy" : "bad"}">${STATUS[s.status] || s.status}</span>`;
    const ready = s.status === "ready";
    const actions = [
      ready && s.needs_lyrics ? `<button class="btn small primary" data-act="lyrics">Escolher letra</button>` : "",
      ready && !s.needs_lyrics ? `<button class="btn small primary" data-act="open">Cantar</button>` : "",
      ready && !s.needs_lyrics ? `<button class="btn small" data-act="lyrics">Letra</button>` : "",
      ready ? `<button class="btn small" data-act="cover">Capa</button>` : "",
      ready ? `<button class="btn small" data-act="edit" title="Corrigir nome e artista">Editar</button>` : "",
      busy && s.status !== "cancelling" ? `<button class="btn small" data-act="cancel">Cancelar</button>` : "",
      s.status === "error" && s.mvsep_failed
        ? `<button class="btn small primary" data-act="retry">Tentar MVSep de novo</button>
           <button class="btn small" data-act="local" title="Usa a sua GPU (~15 min, ventoinhas no máximo)">Separar no PC</button>`
        : ["error", "cancelled"].includes(s.status) ? `<button class="btn small" data-act="retry">Tentar de novo</button>` : "",
      `<button class="btn small danger" data-act="delete" title="Excluir">Excluir</button>`,
    ].join("");
    const note = s.separation_note ? `<div class="msg">${esc(s.separation_note)}</div>` : "";
    const msg = s.status === "error" ? `<div class="msg">${esc(s.error)}</div>`
      : busy ? `<div class="prog"><div class="bar ${s.progress == null ? "indet" : ""}"><i style="width:${((s.progress || 0) * 100).toFixed(1)}%"></i></div>
                 <span class="pct small muted">${esc(progressLabel(s))}</span></div>` : "";
    return `<li class="card ${s.status === "ready" ? "playable" : ""}" data-id="${s.id}">
      <img src="${esc(s.cover || s.thumbnail || `https://i.ytimg.com/vi/${s.id}/mqdefault.jpg`)}" alt="">
      <div><div class="t">${esc(s.title)}</div>
        <div class="sub">${esc(s.artist || s.channel || "")}${s.duration ? " · " + fmtTime(s.duration) : ""}${s.separation_method ? ` · separação: ${s.separation_method === "mvsep" ? "MVSep" : "local"}` : ""}</div>
        <div class="tags">${tag}${ready ? `<select class="genre" title="Gênero (aba da biblioteca)">
          <option value="">sem gênero</option>${known.map((g) => `<option${g === s.genre ? " selected" : ""}>${esc(g)}</option>`).join("")}
          ${s.genre && !known.includes(s.genre) ? `<option selected>${esc(s.genre)}</option>` : ""}
          <option value="+">outro…</option></select>` : ""}</div></div>
      <div class="actions">${actions}</div>${msg}${note}</li>`;
  }).join("") || `<li class="muted">Sua biblioteca está vazia. Busque uma música acima para começar.</li>`;
}

$("#library").addEventListener("click", async (e) => {
  const li = e.target.closest("li[data-id]");
  if (!li) return;
  const id = li.dataset.id, act = e.target.dataset.act;
  if (act === "delete") {
    if (e.target.dataset.confirm !== "1") {          // 2 cliques para excluir
      e.target.dataset.confirm = "1";
      e.target.textContent = "Confirmar?";
      setTimeout(() => { e.target.dataset.confirm = ""; e.target.textContent = "Excluir"; }, 3000);
      return;
    }
    await api(`/api/songs/${id}`, { method: "DELETE" });
  } else if (act === "cancel") await api(`/api/songs/${id}/cancel`, { method: "POST" });
  else if (act === "retry") await api(`/api/songs/${id}/retry`, { method: "POST" });
  else if (act === "local") await api(`/api/songs/${id}/local`, { method: "POST" });
  else if (act === "lyrics") return openLyrics(id);
  else if (act === "cover") return openCover(id);
  else if (act === "edit") return openEdit(id);
  else if (act === "open" || (!act && li.classList.contains("playable"))) {
    // sem letra não abre o karaokê: vai direto para a escolha da letra
    return songsById[id]?.needs_lyrics ? openLyrics(id) : openSong(id);
  }
  refreshLibrary();
});

/* ============================ Escolha da letra / capa ============================ */
// Os popups ficam fora das páginas, para abrirem tanto na biblioteca quanto no player.
$$(".modal").forEach((m) => document.body.appendChild(m));
$$("[data-close]").forEach((b) => b.addEventListener("click", () => (b.closest(".modal").hidden = true)));
$$(".modal").forEach((m) => m.addEventListener("click", (e) => { if (e.target === m && m.id !== "settings-modal") m.hidden = true; }));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") ["lyrics-modal", "cover-modal", "edit-modal"].forEach((id) => ($("#" + id).hidden = true));
});

let editing = null;   // música cujas letra/capa estão sendo escolhidas
const songQuery = (s) => [s.artist || (s.channel || "").replace(/ - Topic$/, ""), s.track || s.title]
  .filter(Boolean).join(" ").replace(/\((official|oficial|audio|áudio|video|vídeo|lyric|letra)[^)]*\)/gi, "").trim();

async function openLyrics(id) {
  editing = await api(`/api/songs/${id}`);
  $("#lyrics-for").textContent = `${editing.title}${editing.duration ? " · áudio de " + fmtTime(editing.duration) : ""}`;
  $("#lyrics-q").value = songQuery(editing);
  // Transcrição automática já feita: mostra a nota e deixa usar assim mesmo
  const q = editing.lyrics_source === "whisper" ? editing.lyrics_quality : null;
  $("#lyrics-current").hidden = !q;
  if (q) {
    $("#lyrics-current-q").textContent = `qualidade ${q.score}%`;
    $("#lyrics-current-q").className = `tag ${q.ok ? "good" : "warn"}`;
    const lrc = await api(`/api/songs/${id}/lyrics`).catch(() => "");
    $("#lyrics-current-prev").textContent = (q.ok ? "" : `${q.label}. `) +
      "Começa com: " + parseLrc(lrc).slice(0, 2).map((l) => l.text).join(" / ");
  }
  $("#lyrics-paste").value = "";
  $$("#lyrics-modal details").forEach((d) => (d.open = false));
  $("#lyrics-modal").hidden = false;
  searchLyrics($("#lyrics-q").value);
}
async function searchLyrics(q) {
  $("#lyrics-info").textContent = "Buscando na LRCLIB…";
  $("#lyrics-results").innerHTML = "";
  try {
    const items = await api(`/api/lyrics/search?q=${encodeURIComponent(q)}${editing.duration ? "&duration=" + editing.duration : ""}`);
    $("#lyrics-info").textContent = items.length
      ? "Sincronizadas primeiro. As sem tempo também funcionam: o app sincroniza pela voz."
      : "Nada na LRCLIB. Tente “Buscar diferente”, cole a letra ou transcreva da voz.";
    $("#lyrics-results").innerHTML = items.slice(0, 12).map((x) => `
      <li class="card">
        <div><div class="t">${esc(x.artist)} — ${esc(x.track)}</div>
          <div class="sub">${esc(x.album || "")}${x.duration ? " · " + fmtTime(x.duration) : ""}</div>
          <div class="tags">
            <span class="tag ${x.synced ? "good" : ""}">${x.synced ? "Sincronizada" : "Sem tempo (alinha pela voz)"}</span>
            ${x.diff != null ? `<span class="tag ${x.diff <= 3 ? "good" : x.diff <= 10 ? "warn" : "bad"}">Δ ${x.diff}s do áudio</span>` : ""}
          </div>
          <div class="prev">${esc(x.preview)}</div></div>
        <div class="actions"><button class="btn small primary" data-lyr="${x.id}">Usar</button></div></li>`).join("");
  } catch (err) {
    $("#lyrics-info").textContent = `Erro: ${err.message}`;
  }
}
$("#lyrics-search").addEventListener("submit", (e) => { e.preventDefault(); searchLyrics($("#lyrics-q").value.trim()); });
async function afterLyricsChosen() {
  $("#lyrics-modal").hidden = true;
  if (current?.id === editing.id) reloadLyrics(editing.id);
  if (!$("#home").hidden) refreshLibrary();
  if (!editing.cover) openCover(editing.id);      // fluxo: letra → capa
}
$("#lyrics-results").addEventListener("click", async (e) => {
  const id = e.target.dataset.lyr;
  if (!id) return;
  e.target.disabled = true;
  e.target.textContent = "Aplicando…";
  try {
    await api(`/api/songs/${editing.id}/lyrics/choose`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lyrics_id: +id }) });
    afterLyricsChosen();
  } catch (err) {
    $("#lyrics-info").textContent = `Erro: ${err.message}`;
    e.target.disabled = false; e.target.textContent = "Usar";
  }
});
$("#lyrics-paste-save").addEventListener("click", async () => {
  const text = $("#lyrics-paste").value.trim();
  if (!text) return;
  await api(`/api/songs/${editing.id}/lyrics`, { method: "PUT", headers: { "Content-Type": "text/plain" }, body: text });
  afterLyricsChosen();
});
$("#lyrics-accept").addEventListener("click", async () => {
  await api(`/api/songs/${editing.id}/lyrics/accept`, { method: "POST" });
  $("#lyrics-modal").hidden = true;
  if (!$("#home").hidden) refreshLibrary();
  if (!editing.cover) openCover(editing.id);
});
$("#lyrics-transcribe").addEventListener("click", async () => {
  await api(`/api/songs/${editing.id}/transcribe`, { method: "POST" });
  afterLyricsChosen();
});

async function openCover(id, q) {
  editing = await api(`/api/songs/${id}`);
  q ??= songQuery(editing);
  $("#cover-q").value = q;
  $("#cover-modal details").open = false;
  $("#cover-modal").hidden = false;
  $("#cover-info").textContent = "Buscando capas…";
  const yt = { url: `https://i.ytimg.com/vi/${editing.id}/hqdefault.jpg`, title: "Miniatura do YouTube" };
  let items = [];
  try { items = await api(`/api/covers?q=${encodeURIComponent(q)}`); } catch {}
  const all = [yt, ...items];
  $("#cover-info").textContent = items.length ? "Clique para escolher." : "Nenhuma capa encontrada; tente “Buscar diferente”.";
  $("#cover-grid").innerHTML = all.map((c) => `
    <button data-cover="${esc(c.url)}" class="${editing.cover === c.url ? "on" : ""}" style="background-image:url('${esc(c.url)}')"
      title="${esc([c.artist, c.title].filter(Boolean).join(" — "))}"><span>${esc(c.title || "")}</span></button>`).join("");
}
$("#cover-search").addEventListener("submit", (e) => { e.preventDefault(); openCover(editing.id, $("#cover-q").value.trim()); });
$("#cover-grid").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-cover]");
  if (!b) return;
  await api(`/api/songs/${editing.id}/cover`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: b.dataset.cover }) });
  $("#cover-modal").hidden = true;
  if (current?.id === editing.id) $("#bg").style.backgroundImage = `url('${b.dataset.cover}')`;
  if (!$("#home").hidden) refreshLibrary();
});

/* ---- corrigir nome e artista ---- */
async function openEdit(id) {
  editing = await api(`/api/songs/${id}`);
  $("#edit-title").value = editing.title || "";
  $("#edit-artist").value = editing.artist || "";
  $("#edit-status").textContent = "";
  $("#edit-modal").hidden = false;
  $("#edit-title").focus();
}
$("#edit-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api(`/api/songs/${editing.id}/info`, { method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: $("#edit-title").value, artist: $("#edit-artist").value }) });
    $("#edit-modal").hidden = true;
    refreshLibrary();
  } catch (err) {
    $("#edit-status").textContent = `Erro: ${err.message}`;
  }
});

/* ============================ Configurações ============================ */
// A chave nunca volta do servidor: só "configurada" + 4 últimos dígitos. Campo vazio = mantém a atual.
const HELP = {
  local: "Usa a sua GPU. Grátis e offline; nessa placa leva ~15 min por música.",
  mvsep: "Envia o áudio ao mvsep.com. Free: usa o modelo gratuito mais forte (voz principal × backing: SDR 10,41 contra 9,45 do local), "
    + "1 música por vez. Se falhar, a música para e você escolhe tentar de novo ou separar no PC.",
  premium: "Premium: voz principal × backing com o Karaoke 124 bands (SDR 10,77), pelo mesmo custo das outras variantes. "
    + "Gasta créditos nas 2 etapas (~1 crédito por minuto de música em cada).",
};
async function openSettings() {
  const s = await api("/api/settings");
  $("#set-method").value = s.separation;
  $("#set-premium").checked = !!s.mvsep_premium;
  $("#set-key").value = "";
  $("#set-key").placeholder = s.mvsep_key_set ? `Chave salva (${s.mvsep_key_hint}) — cole outra para trocar` : "Cole sua chave do mvsep.com";
  $("#settings-status").textContent = "";
  updateMethodUi();
  $("#settings-modal").hidden = false;
}
function updateMethodUi() {
  const m = $("#set-method").value;
  $("#key-field").hidden = $("#premium-field").hidden = m !== "mvsep";
  $("#method-help").textContent = m === "mvsep" && $("#set-premium").checked ? HELP.premium : HELP[m];
}
$("#set-premium").addEventListener("change", updateMethodUi);
async function saveSettings() {
  const body = { separation: $("#set-method").value, mvsep_premium: $("#set-premium").checked };
  const key = $("#set-key").value.trim();
  if (key) body.mvsep_key = key;
  try {
    const s = await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (s.separation === "mvsep" && !s.mvsep_key_set) {
      $("#settings-status").textContent = "Cole a chave da API para usar o MVSep.";
      return;
    }
    $("#settings-modal").hidden = true;
  } catch (err) {
    $("#settings-status").textContent = `Erro: ${err.message}`;
  }
}
$("#open-settings").addEventListener("click", openSettings);
$("#set-method").addEventListener("change", updateMethodUi);
$("#settings-save").addEventListener("click", saveSettings);
$("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") saveSettings(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#settings-modal").hidden) saveSettings(); });

/* ============================ QR code ============================ */
const TUNNEL = {
  on: "Funciona de qualquer rede (endereço pela internet). Na TV, abra esse mesmo endereço no navegador.",
  starting: "Abrindo o endereço pela internet…",
  missing: "cloudflared não instalado: só funciona na mesma rede Wi-Fi. Instale com: winget install Cloudflare.cloudflared",
  error: "O endereço pela internet caiu. Feche e abra o festa.bat de novo.",
  off: "Só funciona neste PC/rede. Para a TV e os celulares entrarem de qualquer lugar, abra o karaokê pelo festa.bat.",
};
async function openQr() {
  $("#qr-modal").hidden = false;
  const t = await api("/api/tv");
  $("#qr-url").textContent = t.lan && t.lan !== t.url ? `${t.url} · TV no mesmo Wi-Fi: ${t.lan}` : t.url;
  $("#qr-note").textContent = TUNNEL[t.tunnel] || "";
  $("#qr-img").src = `/api/qr.svg?_=${Date.now()}`;
  if (t.tunnel === "starting") setTimeout(() => !$("#qr-modal").hidden && openQr(), 3000);
}
$("#open-qr").addEventListener("click", openQr);

/* ============================ Busca ============================ */
$("#search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("#search-q").value.trim();
  if (!q) return;
  if (/youtu\.?be/.test(q)) { await addSong(q); $("#search-q").value = ""; return; }
  stopPreview();
  lastQuery = q;
  openModal();
  $("#search-info").textContent = "Buscando no YouTube…";
  $("#results").innerHTML = "";
  $("#search-more").hidden = $("#show-hidden").hidden = true;
  try {
    // Busca ampla: áudio oficial primeiro, clipes/ao vivo/covers ocultos. A letra é escolhida
    // depois (se não vier sozinha), então nenhuma música fica de fora por falta de letra na base.
    const data = await api(`/api/search?q=${encodeURIComponent(q)}&mode=all`);
    lastResults = data.results;
    lastArtist = data.artist || "";
    lastSynced = [];
    showHidden = false;
    $("#search-info").textContent = data.artist
      ? `Músicas oficiais de ${data.artist}, das mais ouvidas para as menos. “♪ letra sincronizada” = a letra deve vir sozinha.`
      : data.results.length ? "Áudio oficial primeiro. “♪ letra sincronizada” = a letra deve vir sozinha; sem o selo, você escolhe a letra depois."
      : "Nada encontrado.";
    renderResults();
  } catch (err) {
    $("#search-info").textContent = `Erro na busca: ${err.message}`;
  }
});

// Resultados "word sync garantido": música com letra sincronizada + áudio de duração compatível.
function renderSynced(data) {
  const n = data.results.length;
  $("#search-info").textContent = n
    ? `${n} música(s) com sincronia garantida: letra sincronizada + áudio com a mesma duração.`
    : data.lyrics_songs
      ? "A base tem a letra, mas nenhum áudio no YouTube com a mesma duração (clipes e ao vivo são ignorados)."
      : "Nenhuma letra sincronizada encontrada para essa busca.";
  $("#results").innerHTML = data.results.map((r, i) => {
    const [label, cls] = KIND[r.kind] || [r.kind, ""];
    return `<li class="card">
      <img src="${esc(r.thumbnail)}" alt="">
      <div><div class="t">${esc(r.track)}</div>
        <div class="sub">${esc(r.artist)} · ${fmtTime(r.duration)} · <span title="${esc(r.title)}">${esc(r.channel || "")}</span></div>
        <div class="tags">
          ${i === 0 ? `<span class="tag best">Melhor resultado</span>` : ""}
          <span class="tag good" title="Duração da letra: ${fmtTime(r.lyrics_duration)}">✓ Sincronia garantida (Δ ${r.diff}s)</span>
          <span class="tag ${cls}">${label}</span>
        </div></div>
      <div class="actions">${playBtn(r.id)}<button class="btn small primary" data-i="${i}">Adicionar</button></div></li>`;
  }).join("");
  lastSynced = data.results;
  $("#unmatched").textContent = data.unmatched?.length
    ? `Sem áudio compatível: ${data.unmatched.map((u) => `${u.artist} — ${u.track}`).join(", ")}.` : "";
  $("#search-more").hidden = false;
}
let lastSynced = [], lastQuery = "", lastArtist = "";

$("#broad-search").addEventListener("click", async () => {
  stopPreview();
  $("#search-info").textContent = "Buscando no YouTube (sem garantia de sincronia)…";
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(lastQuery)}&mode=all`);
    lastResults = data.results;
    lastArtist = data.artist || "";
    lastSynced = [];
    showHidden = false;
    $("#search-info").textContent = "Resultados amplos: a sincronia depende de achar a letra depois (ou de transcrever a voz).";
    $("#search-more").hidden = true;
    renderResults();
  } catch (err) {
    $("#search-info").textContent = `Erro na busca: ${err.message}`;
  }
});

function renderResults() {
  const visible = lastResults.filter((r) => showHidden || !r.hidden);
  const hiddenCount = lastResults.filter((r) => r.hidden).length;
  $("#results").innerHTML = visible.map((r, i) => {
    const [label, cls] = KIND[r.kind] || [r.kind, ""];
    const lm = r.lyrics_match;
    return `<li class="card ${r.hidden ? "muted-card" : ""}">
      <img src="${esc(r.thumbnail)}" alt="">
      <div><div class="t">${esc(r.name || r.title)}</div>
        <div class="sub">${esc(r.by || r.artist || r.channel || "")} · ${r.duration ? fmtTime(r.duration) : "?"}</div>
        <div class="tags">
          ${i === 0 && !r.hidden && !lastArtist ? `<span class="tag best">Recomendado</span>` : ""}
          <span class="tag ${cls}">${label}</span>
          ${lm ? `<span class="tag good" title="${esc(lm.artist)} — ${esc(lm.track)}">♪ letra sincronizada (Δ ${lm.diff}s)</span>` : ""}
        </div></div>
      <div class="actions">${playBtn(r.id)}<button class="btn small primary" data-url="${esc(r.url)}" data-r="${lastResults.indexOf(r)}">Adicionar</button></div></li>`;
  }).join("");
  $("#show-hidden").hidden = !hiddenCount;
  $("#show-hidden").textContent = showHidden
    ? "Ocultar clipes, covers e outros vídeos" : `Mostrar ${hiddenCount} oculto(s): clipes, covers e outros vídeos`;
}
$("#show-hidden").addEventListener("click", () => { showHidden = !showHidden; renderResults(); });

/* ---- popup de resultados + prévia ---- */
const playBtn = (id) => `<button class="btn small play" data-preview="${esc(id)}" title="Ouvir prévia">▶</button>`;
function openModal() { $("#search-modal").hidden = false; }
function closeModal() { stopPreview(); $("#search-modal").hidden = true; }
function stopPreview() {
  $("#preview").hidden = true;
  $("#preview iframe").src = "about:blank";
  const a = $("#preview-audio");
  a.onerror = null;
  a.pause();
  a.removeAttribute("src");
  a.hidden = true;
  $$("[data-preview]").forEach((b) => { b.classList.remove("on"); b.textContent = "▶"; });
}
$("#modal-close").addEventListener("click", closeModal);
$("#search-modal").addEventListener("click", (e) => { if (e.target.id === "search-modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#search-modal").hidden) closeModal(); });

$("#results").addEventListener("click", async (e) => {
  const pv = e.target.closest("[data-preview]");
  if (pv) {
    const playing = pv.classList.contains("on"), id = pv.dataset.preview;
    stopPreview();
    if (!playing) {
      pv.classList.add("on");
      pv.textContent = "■";
      // 1º: áudio via servidor (funciona mesmo em vídeos com incorporação bloqueada)
      const a = $("#preview-audio");
      a.onerror = () => {     // 2º: player embutido do YouTube (se o servidor não conseguir o áudio)
        a.hidden = true;
        $("#preview iframe").src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1`;
        $("#preview").hidden = false;
      };
      a.src = `/api/preview/${id}`;
      a.hidden = false;
      a.play().catch(() => {});
    }
    return;
  }
  const { url, i } = e.target.dataset;
  if (!url && i == null) return;
  e.target.disabled = true;
  e.target.textContent = "Adicionada ✓";
  if (i != null) {      // resultado "sincronia garantida": leva a letra escolhida junto
    const r = lastSynced[+i];
    await addSong(r.url, { title: r.title, artist: r.artist, track: r.track, channel: r.channel,
                           duration: r.duration, lyrics_id: r.lyrics_id });
  } else {
    const r = lastResults[+e.target.dataset.r];
    await addSong(url, r ? { title: r.title, artist: r.artist || undefined, track: r.track || undefined,
                             channel: r.channel || undefined, duration: r.duration || undefined } : {});
  }
});

async function addSong(url, info = {}) {
  try {
    await api("/api/songs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url, ...info }) });
  } catch (err) {
    $("#search-info").textContent = err.message;
  }
  refreshLibrary();
}

/* ============================ Player ============================ */
function showPage(name) {
  $("#home").hidden = name !== "home";
  $("#player").hidden = name !== "player";
}

$("#back").addEventListener("click", () => {
  engine.pause();
  current = null;
  showPage("home");
  refreshLibrary();
});

async function openSong(id) {
  engine.pause();
  engine.offset = 0;
  current = await api(`/api/songs/${id}`);
  showPage("player");
  fx = { semitones: 0, tempo: 1 };
  $("#semitones").value = "0"; $("#tempo").value = "1";
  offset = store.get(`offset:${id}`, 0); showOffset();
  $("#now-title").textContent = current.title;
  $("#now-sub").textContent = [current.artist || current.channel, current.lyrics_source && `letra: ${current.lyrics_source}`].filter(Boolean).join(" · ");
  $("#bg").style.backgroundImage = `url('${current.cover || `https://i.ytimg.com/vi/${id}/hqdefault.jpg`}')`;
  if (!current.cover) {      // a versão grande só entra se existir: sem ela o YouTube manda um cinza de 120 px
    const big = new Image();
    big.onload = () => {
      if (big.naturalWidth > 200 && current?.id === id && !current.cover) $("#bg").style.backgroundImage = `url('${big.src}')`;
    };
    big.src = `https://i.ytimg.com/vi/${id}/maxresdefault.jpg`;
  }
  $("#play").disabled = true;
  $("#loading").hidden = false;
  $("#loading").textContent = "Carregando áudio…";

  const [lrc, pitch, alignment] = await Promise.all([
    api(`/api/songs/${id}/lyrics`), api(`/api/songs/${id}/pitch`).catch(() => null),
    api(`/api/songs/${id}/alignment`).catch(() => null),
  ]);
  stage.setLrc(lrc);
  if (alignment) stage.setAlignment(alignment);
  $("#align-status").textContent = alignment ? "sincronia por palavra" : "sincronia por linha";
  $("#lrc-text").value = lrc;
  scorer.setRef(pitch);
  scorer.semitones = 0;
  try {
    await engine.load(id, 0, 1);
    applyMix();
    drawWave();
    $("#loading").hidden = true;
    $("#play").disabled = false;
  } catch (err) {
    $("#loading").textContent = `Erro ao carregar áudio: ${err.message}`;
  }
}

function togglePlay() {
  if (!current || $("#play").disabled) return;
  engine.ensureCtx();
  engine.playing ? engine.pause() : engine.play();
}
$("#play").addEventListener("click", togglePlay);
engine.onEnded = () => showFinalScore();
engine.onRecreate = (ctx) => { applyMix(); mic.attach(ctx); };

/* ---- mixer: M (mudo) / S (solo) / volume ---- */
function applyMix() {
  const anySolo = Object.values(mix).some((m) => m.solo);
  for (const s of STEMS) {
    const m = mix[s];
    const g = originalMode ? 1 : m.mute || (anySolo && !m.solo) ? 0 : m.vol;
    engine.setGain(s, g);
    const el = $(`.stem[data-stem="${s}"]`);
    el.querySelector(".m").classList.toggle("on", m.mute);
    el.querySelector(".s").classList.toggle("on", m.solo);
    el.querySelector("input").value = m.vol;
  }
  $("#original").classList.toggle("on", originalMode);
  store.set("mix", mix);
}
Object.assign(mix, store.get("mix", {}));
$$(".stem").forEach((el) => {
  const s = el.dataset.stem;
  el.querySelector(".m").addEventListener("click", () => { mix[s].mute = !mix[s].mute; originalMode = false; applyMix(); });
  el.querySelector(".s").addEventListener("click", () => { mix[s].solo = !mix[s].solo; originalMode = false; applyMix(); });
  el.querySelector("input").addEventListener("input", (e) => { mix[s].vol = +e.target.value; applyMix(); });
});
$("#original").addEventListener("click", () => { originalMode = !originalMode; applyMix(); });

/* ---- tom e velocidade (renderizados no servidor, aplicados ao trocar) ---- */
for (let s = -6; s <= 6; s++) $("#semitones").add(new Option(s > 0 ? `+${s}` : `${s}`, s));
for (const t of [0.7, 0.8, 0.85, 0.9, 0.95, 1, 1.05, 1.1, 1.15, 1.2, 1.3]) $("#tempo").add(new Option(`${t}x`, t));
$("#semitones").value = "0"; $("#tempo").value = "1";

async function applyFx() {
  if (!current) return;
  const next = { semitones: +$("#semitones").value, tempo: +$("#tempo").value };
  if (next.semitones === fx.semitones && next.tempo === fx.tempo) return;
  const pos = engine.songTime(), was = engine.playing;
  engine.pause();
  $("#loading").hidden = false;
  $("#loading").textContent = "Renderizando tom/velocidade… (fica em cache depois)";
  $("#play").disabled = true;
  try {
    await engine.load(current.id, next.semitones, next.tempo);
    fx = next;
    scorer.semitones = fx.semitones;
    engine.offset = pos / engine.tempo;
    drawWave();
    if (was) engine.play();
  } catch (err) {
    $("#semitones").value = fx.semitones; $("#tempo").value = fx.tempo;
    alertToast(`Falhou: ${err.message}`);
  }
  $("#loading").hidden = true;
  $("#play").disabled = false;
}
$("#semitones").addEventListener("change", applyFx);
$("#tempo").addEventListener("change", applyFx);

/* ---- aparência ---- */
const look = store.get("look", { blur: 14, bright: 0.55, overlay: false, style: "fill" });
function applyLook() {
  document.documentElement.style.setProperty("--blur", `${look.blur}px`);
  document.documentElement.style.setProperty("--bright", look.bright);
  $("#pitch-canvas").hidden = !look.overlay;
  $("#blur").value = look.blur; $("#bright").value = look.bright; $("#overlay").checked = look.overlay;
  store.set("look", look);
}
function applyStyle() {
  stage.setMode(look.style || "fill");
  $$("#lyric-style button").forEach((b) => b.classList.toggle("on", b.dataset.style === (look.style || "fill")));
  store.set("look", look);
}
$$("#lyric-style button").forEach((b) => b.addEventListener("click", () => { look.style = b.dataset.style; applyStyle(); }));
applyStyle();
$("#blur").addEventListener("input", (e) => { look.blur = +e.target.value; applyLook(); });
$("#bright").addEventListener("input", (e) => { look.bright = +e.target.value; applyLook(); });
$("#overlay").addEventListener("change", (e) => { look.overlay = e.target.checked; applyLook(); });
applyLook();

/* ---- menus do console (Aparência, Letra, opções do microfone): um aberto por vez ---- */
document.addEventListener("click", (e) => {
  $$("details.pop[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $$("details.pop[open]").forEach((d) => (d.open = false)); });

/* ---- linha do tempo ---- */
function drawWave() {
  const c = $("#wave canvas"), dpr = devicePixelRatio || 1;
  c.width = c.clientWidth * dpr; c.height = c.clientHeight * dpr;
  const g = c.getContext("2d"), n = Math.floor(c.width / (3 * dpr)), p = engine.peaks(n);
  g.clearRect(0, 0, c.width, c.height);
  g.fillStyle = "rgba(125,180,255,.5)";
  p.forEach((v, i) => {
    const h = Math.max(1, v * c.height * 0.9);
    g.fillRect(i * 3 * dpr, (c.height - h) / 2, 2 * dpr, h);
  });
}
window.addEventListener("resize", () => { if (current) { drawWave(); stage.scrollTo(stage.idx); } });
$("#wave").addEventListener("click", (e) => {
  if (!engine.duration) return;
  const r = e.currentTarget.getBoundingClientRect();
  engine.seek(((e.clientX - r.left) / r.width) * engine.duration);
  scorer.reset();
});

/* ---- sincronia da letra ---- */
function showOffset() { $("#offset-val").textContent = `${offset > 0 ? "+" : ""}${offset.toFixed(1)}s`; }
$$("[data-off]").forEach((b) => b.addEventListener("click", () => {
  offset = Math.round((offset + +b.dataset.off) * 10) / 10;
  showOffset();
  store.set(`offset:${current.id}`, offset);
}));
$("#offset-reset").addEventListener("click", () => { offset = 0; showOffset(); store.set(`offset:${current.id}`, 0); });

/* ---- tela cheia ---- */
function toggleFullscreen() {
  document.fullscreenElement ? document.exitFullscreen() : $("#deck").requestFullscreen();
}
$("#fullscreen").addEventListener("click", toggleFullscreen);
$("#stage").addEventListener("dblclick", toggleFullscreen);
document.addEventListener("fullscreenchange", () => {
  $("#dock").classList.remove("show");
  setTimeout(() => { stage.scrollTo(stage.idx); drawWave(); }, 80);
});
// Em tela cheia: controles aparecem com o mouse no terço de baixo (ou sobre eles) e somem após 2,5 s.
let dockTimer = 0;
$("#deck").addEventListener("mousemove", (e) => {
  if (!document.fullscreenElement) return;
  const deck = $("#deck"), dock = $("#dock");
  deck.classList.remove("idle");
  const near = e.clientY > window.innerHeight * 0.66 || dock.contains(e.target);
  dock.classList.toggle("show", near);
  clearTimeout(dockTimer);
  dockTimer = setTimeout(() => {
    if (!dock.matches(":hover")) dock.classList.remove("show");
    deck.classList.add("idle");          // esconde o cursor
  }, 2500);
});
document.addEventListener("keydown", (e) => {
  if (!current || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  else if (e.key === "f" || e.key === "F") toggleFullscreen();
  else if (e.key === "ArrowRight") { e.preventDefault(); engine.seek(engine.songTime() + 5); scorer.reset(); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); engine.seek(engine.songTime() - 5); scorer.reset(); }
});

/* ---- microfone ---- */
async function listMics() {
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
  const sel = $("#mic-device"), saved = store.get("micDevice", "");
  sel.innerHTML = "";
  devs.forEach((d, i) => sel.add(new Option(d.label || `Microfone ${i + 1}`, d.deviceId)));
  if (devs.some((d) => d.deviceId === saved)) sel.value = saved;
  sel.hidden = !devs.length;
}
async function startMic() {
  try {
    const wasPlaying = engine.playing;
    await mic.start(engine.ensureCtx(), $("#mic-device").value || store.get("micDevice", ""), $("#mic-echo").checked);
    await listMics();
    if (wasPlaying) engine.ctx.resume();
    $("#mic").classList.add("on");
    $("#score-box").hidden = false;
    scorer.reset();
  } catch (err) {
    mic.stop();
    $("#mic").classList.remove("on");
    alertToast(err.name === "NotAllowedError" ? "Permissão do microfone negada no navegador."
      : err.name === "NotFoundError" ? "Nenhum microfone encontrado."
      : `Microfone indisponível: ${err.message}`);
  }
}
$("#mic").addEventListener("click", () => {
  if (mic.on) { mic.stop(); $("#mic").classList.remove("on"); return; }
  startMic();
});
$("#mic-device").addEventListener("change", (e) => { store.set("micDevice", e.target.value); if (mic.on) startMic(); });
$("#mic-echo").addEventListener("change", () => mic.on && startMic());

/* ---- nota ---- */
function showFinalScore() {
  const s = scorer.score;
  if (s == null) return;
  const t = $("#toast");
  t.innerHTML = `Nota final<b>${s}</b><span class="muted small">${s >= 90 ? "Arrasou!" : s >= 70 ? "Mandou bem!" : s >= 50 ? "Quase lá" : "Bora treinar mais um pouco"}</span>`;
  t.hidden = false;
  setTimeout(() => (t.hidden = true), 5000);
}
function alertToast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  setTimeout(() => (t.hidden = true), 4000);
}
$("#end-score").addEventListener("click", () => { showFinalScore(); scorer.reset(); });

/* ---- editor de letra ---- */
$("#toggle-editor").addEventListener("click", () => {
  if (document.fullscreenElement) document.exitFullscreen();
  $("#lrc-editor").hidden = !$("#lrc-editor").hidden;
});
$("#lrc-close").addEventListener("click", () => ($("#lrc-editor").hidden = true));
$("#lrc-save").addEventListener("click", async () => {
  const lrc = $("#lrc-text").value;
  await api(`/api/songs/${current.id}/lyrics`, { method: "PUT", headers: { "Content-Type": "text/plain" }, body: lrc });
  stage.setLrc(lrc);   // o servidor realinha e as linhas chegam pelo SSE
  $("#lrc-editor").hidden = true;
});
$("#choose-lyrics").addEventListener("click", () => {
  if (document.fullscreenElement) document.exitFullscreen();
  openLyrics(current.id);
});
$("#realign").addEventListener("click", () => api(`/api/songs/${current.id}/realign`, { method: "POST" }));

/* ============================ Eventos (SSE) ============================ */
// K.listen: SSE, ou consulta longa quando o SSE não chega (túnel do Cloudflare).
const onEvent = {};
onEvent.status = async (ev) => {
  if (!$("#home").hidden) refreshLibrary();
  if (ev.id !== current?.id) return;
  if (ev.status === "ready") {
    const alignment = await api(`/api/songs/${ev.id}/alignment`).catch(() => null);
    if (alignment) stage.setAlignment(alignment);
    $("#align-status").textContent = alignment ? "sincronia por palavra" : "sincronia por linha";
  } else {
    if (ev.status === "aligning") {      // letra nova (ou a mesma): palavras do zero, na hora —
      stage.resetAlignment();            // as linhas alinhadas já vão chegar enquanto a letra carrega
      reloadLyrics(ev.id, true);
    }
    $("#align-status").textContent = STATUS[ev.status] || ev.status;
  }
};
// Recarrega a letra da música aberta (palco + editor). Sem isso, trocar a letra pelo popup com o
// player aberto deixava a letra ANTIGA no palco e no editor — e salvar o editor a trazia de volta.
async function reloadLyrics(id, keepAligned = false) {
  const lrc = await api(`/api/songs/${id}/lyrics`).catch(() => null);
  if (lrc == null || current?.id !== id) return;
  stage.setLrc(lrc, keepAligned);
  $("#lrc-text").value = lrc;
}
onEvent.align = (ev) => {
  if (ev.id !== current?.id) return;
  stage.patchLine(ev.index, ev.line);
  $("#align-status").textContent = `Alinhando ${ev.index + 1}/${ev.total}…`;
};
onEvent.deleted = () => !$("#home").hidden && refreshLibrary();
onEvent.progress = (ev) => !$("#home").hidden && updateProgress(ev);
K.listen(onEvent);

/* ============================ Loop de quadro ============================ */
function frame() {
  if (current && engine.ctx) {
    engine.watchdog();
    const t = engine.songTime();
    stage.update(t - offset);
    if (mic.on) {
      const sung = mic.read();
      if (engine.playing) scorer.tick(t - mic.latency * engine.tempo, sung);   // quando foi cantado
      $("#mic-level i").style.width = `${clamp(mic.level * 600, 0, 100)}%`;
    }
    if (look.overlay) scorer.draw(t);
    const s = scorer.score;
    $("#score").textContent = s ?? "--";
    const tt = `${fmtTime(t)} / ${fmtTime(engine.duration)}`;
    $("#time").textContent = tt;
    $("#fs-time").textContent = tt;
    $("#fs-score").textContent = mic.on && s != null ? `Nota ${s}` : "";
    if (engine.duration) $("#playhead").style.left = `${(t / engine.duration) * 100}%`;
    $("#play").textContent = engine.playing ? "❚❚" : "▶";
  }
  requestAnimationFrame(frame);
}

refreshLibrary();
setInterval(() => !$("#home").hidden && refreshLibrary(), 15000);   // fallback do SSE
requestAnimationFrame(frame);
