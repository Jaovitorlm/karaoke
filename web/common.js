/* Código compartilhado entre o PC (app.js), a TV (tv.js) e o celular (celular.js).
   Escrito em ES2015 sem recursos novos (sem ?. ?? campos de classe async/await): navegadores de
   smart TV costumam ser Chromium antigo. Exporta tudo em window.K. */
(function () {
  "use strict";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function clamp(x, a, b) { return Math.min(b, Math.max(a, x)); }
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  function fmtTime(s) { s = Math.max(0, s || 0); return Math.floor(s / 60) + ":" + pad2(Math.floor(s % 60)); }

  // fetch que devolve JSON (ou texto) e transforma erro HTTP em Error com a mensagem do servidor.
  // `opts.json`: corpo a enviar como JSON (vira POST se o método não for dito).
  function api(path, opts) {
    opts = opts || {};
    // Sempre confere com o servidor: sem isso, depois de corrigir a letra, o navegador
    // reaproveitava o alinhamento antigo e a tela continuava com o texto velho.
    if (!opts.cache) opts.cache = "no-cache";
    if (opts.json !== undefined) {
      opts.method = opts.method || "POST";
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    return fetch(path, opts).then(function (r) {
      var type = r.headers.get("content-type") || "";
      if (!r.ok) {
        return r.text().then(function (t) {
          var msg = t;
          try { msg = JSON.parse(t).detail || t; } catch (e) { /* texto puro */ }
          var err = new Error(msg || r.statusText);
          err.status = r.status;
          throw err;
        });
      }
      return type.indexOf("json") >= 0 ? r.json() : r.text();
    });
  }

  /* ------------------------------------ eventos ------------------------------------- */
  // Eventos do servidor: SSE quando chega; senão consulta longa (/api/poll). O túnel gratuito do
  // Cloudflare não repassa SSE, e aí o "hello" inicial nunca aparece.
  // handlers = { tipo: function (evento) {} }; onReady() roda ao (re)conectar.
  function listen(handlers, onReady) {
    var es = null, alive = false, polling = false, seq = -1;
    function dispatch(ev) { if (handlers[ev.type]) handlers[ev.type](ev); }
    function poll() {
      api("/api/poll?since=" + seq).then(function (r) {
        var first = seq < 0;
        seq = r.seq;
        if ((first || r.reset) && onReady) onReady();
        r.events.forEach(dispatch);
        poll();
      }).catch(function () { setTimeout(poll, 3000); });
    }
    function fallback() {
      if (alive || polling) return;
      polling = true;
      if (es) es.close();
      poll();
    }
    if (!window.EventSource) return fallback();
    es = new EventSource("/api/events");
    es.addEventListener("hello", function () { alive = true; if (onReady) onReady(); });
    Object.keys(handlers).forEach(function (type) {
      es.addEventListener(type, function (e) { alive = true; handlers[type](JSON.parse(e.data)); });
    });
    setTimeout(fallback, 4000);
  }

  /* ------------------------------ estado do processamento ------------------------------ */
  var STATUS = {
    queued: "Na fila", downloading: "Baixando",
    separating: "Separando faixas", lyrics: "Buscando letra", transcribing: "Transcrevendo a letra (Whisper)",
    aligning: "Alinhando palavras", pitch: "Analisando voz", ready: "Pronta", error: "Erro",
    cancelling: "Cancelando…", cancelled: "Cancelada"
  };
  var ACTIVE = ["queued", "downloading", "separating", "lyrics", "transcribing", "aligning", "pitch", "cancelling"];

  function fmtEta(s) {
    if (s == null) return "";
    if (s < 60) return "menos de 1 min";
    if (s < 3600) return "~" + Math.round(s / 60) + " min";
    return "~" + Math.floor(s / 3600) + " h " + pad2(Math.round((s % 3600) / 60)) + " min";
  }

  function mvsepText(m) {
    var head = "MVSEP etapa " + (m.stage || 1) + "/2: ";
    if (m.state === "busy") return "MVSEP: esperando a música anterior sair da fila deles";
    if (m.state === "upload") return head + "enviando";
    if (m.state === "download") return head + "baixando as faixas";
    if (m.state === "queue") {
      var pos = m.order ? " (posição " + m.order + (m.count ? " de " + m.count : "") + ")" : "";
      return head + "na fila deles" + pos;
    }
    if (m.state === "processing") return head + "processando" + (m.of ? " " + m.done + "/" + m.of : "");
    return head + m.state;
  }

  // Texto da etapa: "Separando faixas · MVSEP etapa 1/2: na fila deles (posição 3 de 7) · 12% · pronta em ~14 min"
  function describe(s) {
    var parts = [STATUS[s.status] || s.status];
    if (s.status === "queued" && s.ahead) {
      parts[0] = "Na fila (" + s.ahead + (s.ahead > 1 ? " músicas" : " música") + " antes)";
    }
    if (s.status === "separating" && s.mvsep) parts.push(mvsepText(s.mvsep));
    if (s.progress != null && s.status !== "queued") parts.push(Math.floor(s.progress * 100) + "%");
    if (s.eta != null && ACTIVE.indexOf(s.status) >= 0) parts.push("pronta em " + fmtEta(s.eta));
    return parts.join(" · ");
  }

  // Versão curta, para a festa (TV e celular): "Preparando · pronta em ~14 min". O detalhe fica no PC.
  function describeShort(s) {
    if (s.status === "cancelling" || s.status === "cancelled" || s.status === "error") return STATUS[s.status];
    return (s.status === "queued" ? "Na fila" : "Preparando") + (s.eta != null ? " · pronta em " + fmtEta(s.eta) : "…");
  }

  /* ------------------------------------ gêneros ------------------------------------- */
  // Abas da biblioteca: gêneros presentes, do mais cheio para o mais vazio; "" = sem gênero.
  function genres(songs) {
    var count = {};
    songs.forEach(function (s) { var g = s.genre || ""; count[g] = (count[g] || 0) + 1; });
    return Object.keys(count).filter(Boolean).sort(function (a, b) {
      return count[b] - count[a] || a.localeCompare(b);
    }).concat(count[""] && Object.keys(count).length > 1 ? [""] : []);
  }
  // HTML das abas. `current`: null = Todas; "" = sem gênero. `allLast`: "Todas" no fim (TV e celular).
  function genreTabs(songs, current, allLast) {
    var gs = genres(songs);
    if (!gs.length) return "";
    var all = '<button data-g="*" class="' + (current == null ? "on" : "") + '">Todas</button>';
    var tabs = gs.map(function (g) {
      return '<button data-g="' + esc(g) + '" class="' + (current === g ? "on" : "") + '">' + esc(g || "Outras") + "</button>";
    }).join("");
    return allLast ? tabs + all : all + tabs;
  }
  function inGenre(s, current) { return current == null || (s.genre || "") === current; }

  /* ------------------------------------- letra -------------------------------------- */
  function parseLrc(text) {
    var offset = 0, lines = [];
    String(text || "").split(/\r?\n/).forEach(function (raw) {
      var off = raw.match(/^\[offset:\s*([+-]?\d+)\]/i);
      if (off) { offset = +off[1] / 1000; return; }
      var re = /\[(\d+):(\d+(?:\.\d+)?)\]/g, m, tags = [];
      while ((m = re.exec(raw))) tags.push(m);
      if (!tags.length) return;
      var txt = raw.replace(/\[[^\]]*\]/g, "").replace(/<[^>]*>/g, "").trim();
      tags.forEach(function (t) { lines.push({ t: +t[1] * 60 + +t[2], text: txt }); });
    });
    lines.sort(function (a, b) { return a.t - b.t; });
    lines.forEach(function (l) { l.t -= offset; });
    return lines.filter(function (l) { return l.text; });
  }

  // Palco: letra inteira rolando, linha atual centralizada, palavras preenchendo e a bolinha.
  // O relógio vem de fora (update(t)): os tempos já estão aqui, o destaque não depende da rede.
  function LyricsStage(stage, viewport, box, ball) {
    this.stage = stage; this.viewport = viewport; this.box = box; this.ball = ball;
    this.lrcLines = []; this.aligned = []; this.lines = []; this.idx = -2;
    this.lineEls = []; this.wordEls = []; this.mode = "fill";
    this.LEAD = 0.3;     // a linha "acende" um pouco antes da 1ª palavra
    this.HOP = 0.32;     // duração do pulo da bolinha entre palavras
    this.GAP = 6;        // trecho instrumental: >= GAP s sem voz
    this.emptyText = "Sem letra ainda.";
    this.gapEl = document.createElement("div");      // linha das notinhas (entra na lista no instrumental)
    this.gapEl.className = "ln gap-ln";
    this.gapEl.innerHTML = '<div class="notes"><span>♪</span><span>♫</span><span>♪</span></div>' +
      '<div class="dots"><i></i><i></i><i></i></div><span class="left mono"></span>';
  }
  var P = LyricsStage.prototype;
  P.setMode = function (mode) {
    this.mode = mode;
    this.stage.classList.toggle("ballmode", mode === "ball");
    this.wordEls.forEach(function (els) {
      els.forEach(function (el) { el.classList.remove("lit"); el.style.removeProperty("--p"); });
    });
  };
  P.scrollToEl = function (el) {
    var y = this.viewport.clientHeight * 0.45 - (el.offsetTop + el.offsetHeight / 2);
    this.box.style.transform = "translateY(" + y + "px)";
    this.box.style.webkitTransform = "translateY(" + y + "px)";
  };
  P.setLrc = function (text, keepAligned) {
    var p = parseLrc(text);
    this.lrcLines = p.map(function (l, i) { return { start: l.t, end: p[i + 1] ? p[i + 1].t : l.t + 5, text: l.text }; });
    if (!keepAligned) this.aligned = [];
    this.rebuild();
  };
  P.setAlignment = function (data) { this.aligned = data.lines; this.rebuild(); };
  // Novo alinhamento começando: esquece o antigo (o Whisper reenvia linhas já prontas).
  P.resetAlignment = function () { this.aligned = []; this.rebuild(); };
  P.patchLine = function (index, line) { this.aligned[index] = line; this.rebuild(); };
  P.rebuild = function () {
    var done = this.aligned.filter(Boolean);
    var last = done.length ? done[done.length - 1].end : -Infinity;
    this.lines = done.concat(this.lrcLines.filter(function (l) { return l.start > last; }));
    this.box.innerHTML = this.lines.map(function (l, i) {
      return '<div class="ln" data-i="' + i + '">' + (l.words
        ? l.words.map(function (w) { return '<span class="w ' + w.kind + '">' + esc(w.text) + "</span>"; }).join(" ")
        : esc(l.text)) + "</div>";
    }).join("") || '<div class="ln">' + esc(this.emptyText) + "</div>";
    this.lineEls = [].slice.call(this.box.children);
    this.wordEls = this.lineEls.map(function (el) { return [].slice.call(el.querySelectorAll(".w")); });
    this.idx = -2;
  };
  P.scrollTo = function (i) {
    if (this.gapEl.parentNode) return this.scrollToEl(this.gapEl);   // no instrumental: centra as notinhas
    var el = this.lineEls[Math.max(0, i)];
    if (el) this.scrollToEl(el);
  };
  P.update = function (t) {
    // liga/desliga a bolinha só quando muda (trocar a classe todo quadro reinicia a transição)
    this.ball.classList.toggle("on", this.render(t) === true);
  };
  P.gapAt = function (t) {
    var L = this.lines;
    if (!L.length) return null;
    var i = -1;
    while (i + 1 < L.length && L[i + 1].start - this.LEAD <= t) i++;
    var prevEnd = i < 0 ? 0 : (L[i].words ? L[i].end : null);
    if (prevEnd == null || t < prevEnd + 0.6) return null;     // ainda terminando a última palavra
    var next = i + 1 < L.length ? i + 1 : null;
    var nextStart = next != null ? L[next].start : Infinity;
    if (nextStart - prevEnd < this.GAP) return null;
    return { next: next, remaining: next != null ? nextStart - t : null };
  };
  P.showGap = function (g) {
    var self = this, key = "gap:" + g.next, box = this.gapEl, r = g.remaining;
    if (this.idx !== key) {
      // a linha das notinhas entra NA LISTA, logo antes do próximo verso; a letra segue visível
      this.lineEls.forEach(function (el, k) {
        el.classList.remove("cur"); el.classList.remove("lineonly");
        el.classList.toggle("past", g.next == null || k < g.next);
      });
      var before = g.next != null ? this.lineEls[g.next] : null;
      this.box.insertBefore(box, before || null);
      this.idx = key;
      requestAnimationFrame(function () { self.scrollToEl(box); });
    }
    box.classList.toggle("count", r != null && r <= 3);
    var left = box.querySelector(".left");
    if (r != null && r <= 3) {
      var n = Math.ceil(r);                                          // 3, 2, 1
      [].forEach.call(box.querySelectorAll(".dots i"), function (d, k) { d.classList.toggle("off", k >= n); });
      left.textContent = "";
    } else {
      left.textContent = r != null ? Math.ceil(r) + "s" : "";
    }
  };
  P.render = function (t) {
    var self = this, g = this.gapAt(t);
    if (g) return this.showGap(g);
    if (this.gapEl.parentNode) {
      this.gapEl.parentNode.removeChild(this.gapEl);
      this.idx = -2;                                                   // força redesenhar as classes
    }
    var L = this.lines, i = -1;
    while (i + 1 < L.length && L[i + 1].start - this.LEAD <= t) i++;
    if (i !== this.idx) {
      this.lineEls.forEach(function (el, k) {
        el.classList.toggle("cur", k === i);
        el.classList.toggle("past", k < i);
        el.classList.toggle("lineonly", k === i && !L[k].words);
      });
      this.idx = i;
      requestAnimationFrame(function () { self.scrollTo(i); });   // depois do novo tamanho de fonte
    }
    if (i < 0) return;
    var line = L[i];
    if (!line.words) {
      var dur = Math.min(line.end - line.start, Math.max(1.5, line.text.length * 0.11));
      this.lineEls[i].style.setProperty("--p", clamp((t - line.start) / dur, 0, 1) * 100 + "%");
      return;
    }
    var ws = line.words, els = this.wordEls[i], ball = this.mode === "ball", k = -1;
    ws.forEach(function (w, j) {
      if (ball) {        // estilo bolinha: acende inteira quando a bola pousa
        els[j].classList.toggle("lit", w.start <= t);
      } else {           // estilo preencher: gradual ao longo da duração da palavra
        els[j].style.setProperty("--p", clamp((t - w.start) / Math.max(0.05, w.end - w.start), 0, 1) * 100 + "%");
      }
      if (w.start <= t) k = j;
    });
    if (!ball || t > line.end + 0.6) return;
    this.placeBall(t, ws, els, k);
    return true;
  };
  // Bolinha: pousa em cada palavra no início dela e pula (parábola) para a próxima.
  P.placeBall = function (t, ws, els, k) {
    var sr = this.stage.getBoundingClientRect();
    function pos(j) {
      var r = els[j].getBoundingClientRect();
      return { x: r.left - sr.left + r.width / 2, y: r.top - sr.top };
    }
    var a, b, u = 0;
    if (k < 0) {                                         // entrando na 1ª palavra
      var p = pos(0);
      a = { x: p.x - 40, y: p.y }; b = p;
      u = clamp(1 - (ws[0].start - t) / this.HOP, 0, 1);
    } else if (k + 1 < ws.length) {
      a = pos(k); b = pos(k + 1);
      var hopStart = Math.max(ws[k].start, ws[k + 1].start - this.HOP);
      u = t < hopStart ? 0 : clamp((t - hopStart) / (ws[k + 1].start - hopStart), 0, 1);
    } else {
      a = b = pos(k);
    }
    var x = a.x + (b.x - a.x) * u;
    var h = Math.min(28, 10 + Math.abs(b.x - a.x) * 0.15);
    var y = a.y + (b.y - a.y) * u - 10 - h * 4 * u * (1 - u);
    var tr = "translate(" + (x - 6) + "px, " + (y - 6) + "px)";
    this.ball.style.transform = tr;
    this.ball.style.webkitTransform = tr;
  };

  window.K = {
    esc: esc, clamp: clamp, fmtTime: fmtTime, fmtEta: fmtEta, api: api, listen: listen, STATUS: STATUS, ACTIVE: ACTIVE,
    describe: describe, describeShort: describeShort, genres: genres, genreTabs: genreTabs, inGenre: inGenre, parseLrc: parseLrc, LyricsStage: LyricsStage
  };
})();
