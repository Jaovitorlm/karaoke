/* Tela da TV: biblioteca + QR code; ao escolher uma música (pelo controle da TV ou por um
   celular), toca um <audio> com a mixagem leve (AAC ~5 MB) e mostra a letra em tela cheia.
   ES2015 sem async/await nem ?. (Chromium antigo de smart TV). */
(function () {
  "use strict";
  var K = window.K, api = K.api;
  function $(s) { return document.querySelector(s); }
  function store(k, v) {
    try {
      if (v === undefined) { var x = localStorage.getItem(k); return x == null ? null : JSON.parse(x); }
      localStorage.setItem(k, JSON.stringify(v));
    } catch (e) { return null; }
  }

  var INTRO_SECONDS = 4;
  var SILENT = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQAAAAA=";

  var audio = new Audio();
  audio.preload = "auto";
  var stage = new K.LyricsStage($("#tv"), $("#viewport"), $("#lines"), $("#ball"));
  stage.emptyText = "Esta música está sem letra";

  var st = {
    songs: [], list: [], genre: "Sertanejo", sel: 0, onTabs: false, unlocked: false,   // list = músicas da aba atual; onTabs: controle nas abas
    phase: "home",                                         // home | loading | intro | playing | score
    song: null, mix: "guide", want: false,               // want: deveria estar tocando?
    delay: store("tvDelay") || 0,                          // atraso do som desta TV/caixa (s)
    introTimer: 0, scoreTimer: 0, pending: null
  };

  /* ---------------------------------- relógio ---------------------------------- */
  // currentTime do <audio> anda em degraus (~250 ms em alguns navegadores): interpola entre eles.
  var clk = { ct: 0, at: 0 };
  function songTime() {
    var ct = audio.currentTime, now = performance.now();
    if (ct !== clk.ct || audio.paused) { clk.ct = ct; clk.at = now; return ct; }
    return ct + Math.min(0.5, (now - clk.at) / 1000);
  }
  function frame() {
    if (st.phase === "playing" || st.phase === "intro") {
      var t = songTime();
      stage.update(t - st.delay);
      var dur = audio.duration || (st.song && st.song.duration) || 0;
      $("#clock").textContent = K.fmtTime(t) + " / " + K.fmtTime(dur);
      $("#progress i").style.width = (dur ? Math.min(100, (t / dur) * 100) : 0) + "%";
    }
    requestAnimationFrame(frame);
  }

  /* ----------------------------------- telas ----------------------------------- */
  var toastTimer = 0;
  function toast(msg) {
    var el = $("#toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.hidden = true; }, 3000);
  }
  function titleOf(s) { return s.track || s.title || "Música"; }
  function artistOf(s) { return s.artist || (s.channel || "").replace(/ - Topic$/, ""); }
  function thumb(s) { return s.cover || s.thumbnail || ("https://i.ytimg.com/vi/" + s.id + "/mqdefault.jpg"); }
  function playable(s) { return s.status === "ready" && !s.needs_lyrics; }

  var COLS = 4;                              // capas por linha (o mesmo 25% do tv.css)
  function inTab(s) { return K.inGenre(s, st.genre); }
  function renderSongs() {
    if (st.songs.length && st.genre != null && !st.songs.some(function (s) { return (s.genre || "") === st.genre; })) {
      var first = K.genres(st.songs)[0];
      st.genre = first == null ? null : first;
    }
    $("#genres").innerHTML = K.genreTabs(st.songs, st.genre, true);
    var list = st.list = st.songs.filter(inTab);
    st.sel = Math.max(0, Math.min(list.length - 1, st.sel));
    $("#songs").innerHTML = list.length ? list.map(function (s, i) {
      var state = playable(s) ? "" : s.status === "ready" ? "Sem letra ainda" : K.describeShort(s);
      return '<li data-i="' + i + '" class="' + (playable(s) ? "" : "busy") + '"><div class="pic"><img src="' + K.esc(thumb(s)) +
        '" alt=""><div class="txt"><div class="t">' + K.esc(titleOf(s)) + '</div><div class="s">' + K.esc(artistOf(s)) + "</div></div>" +
        (state ? '<div class="state"' + (K.ACTIVE.indexOf(s.status) >= 0 ? ' data-prog="' + K.esc(s.id) + '"' : "") + ">" + K.esc(state) + "</div>" : "") +
        "</div></li>";
    }).join("") : '<li class="empty">Nenhuma música ainda. Leia o QR code e adicione a primeira!</li>';
    showSel();
  }
  // Acende a capa (ou a aba) em que o controle está e a mantém visível, sem scrollIntoView({block}).
  function showSel() {
    var items = $("#songs").children, box = $("#songs"), el = st.list.length ? items[st.sel] : null;
    $("#genres").className = st.onTabs ? "focus" : "";
    for (var i = 0; i < items.length; i++) items[i].classList.toggle("sel", !st.onTabs && items[i] === el);
    var tab = $("#genres .on"), bar = $("#genres");
    if (tab) {
      if (tab.offsetLeft < bar.scrollLeft) bar.scrollLeft = tab.offsetLeft;
      else if (tab.offsetLeft + tab.offsetWidth > bar.scrollLeft + bar.clientWidth) bar.scrollLeft = tab.offsetLeft + tab.offsetWidth - bar.clientWidth;
    }
    if (!el) return;
    var gap = el.offsetHeight * 0.08;          // a capa acesa cresce: folga para não cortar
    if (el.offsetTop - gap < box.scrollTop) box.scrollTop = el.offsetTop - gap;
    else if (el.offsetTop + el.offsetHeight + gap > box.scrollTop + box.clientHeight) box.scrollTop = el.offsetTop + el.offsetHeight + gap - box.clientHeight;
  }
  function setGenre(g) {
    st.genre = g;
    st.sel = 0;
    renderSongs();
    $("#songs").scrollTop = 0;
  }
  // Setas do controle: andam entre as capas; subindo da primeira linha chega-se às abas, onde
  // ← → troca o gênero e ↓ (ou OK) volta para as capas.
  function arrow(dx, dy) {
    if (st.onTabs) {
      if (dy > 0) { st.onTabs = false; return showSel(); }
      var tabs = K.genres(st.songs).concat([null]), i = tabs.indexOf(st.genre) + dx;
      if (dx && i >= 0 && i < tabs.length) setGenre(tabs[i]);
      return;
    }
    var n = st.list.length, col = st.sel % COLS, row = Math.floor(st.sel / COLS);
    if (dy < 0 && (row === 0 || !n)) {
      if (K.genres(st.songs).length) st.onTabs = true;
    } else if (dy < 0) st.sel -= COLS;
    else if (dy > 0) { if (row < Math.floor((n - 1) / COLS)) st.sel = Math.min(n - 1, st.sel + COLS); }
    else if (dx > 0) { if (col < COLS - 1 && st.sel < n - 1) st.sel++; }
    else if (col > 0) st.sel--;
    showSel();
  }
  $("#genres").addEventListener("click", function (e) {
    var g = e.target.getAttribute("data-g");
    if (g == null) return;
    st.onTabs = false;
    setGenre(g === "*" ? null : g);
  });
  $("#songs").addEventListener("click", function (e) {
    var li = e.target;
    while (li && li.tagName !== "LI") li = li.parentNode;
    if (!li || li.getAttribute("data-i") == null) return;
    st.sel = +li.getAttribute("data-i");
    st.onTabs = false;
    showSel();
    open(st.list[st.sel]);
  });

  function report() {
    api("/api/tv/state", { json: { song_id: st.song ? st.song.id : null, playing: !!st.song && st.want, mix: st.mix } })
      .catch(function () {});
  }

  function showHome() {
    st.phase = "home";
    $("#home").hidden = false;
    $("#intro").hidden = true;
    renderSongs();
  }

  /* ---------------------------------- tocar ---------------------------------- */
  function open(song) {
    if (!song) return;
    if (!playable(song)) return toast(song.status === "ready" ? "Essa música está sem letra" : "Essa música ainda não está pronta");
    if (!st.unlocked) { st.pending = song; return; }
    hideScore();
    clearInterval(st.introTimer);
    audio.pause();
    st.song = song;
    st.want = false;
    st.phase = "loading";
    $("#now-title").textContent = titleOf(song);
    $("#now-sub").textContent = artistOf(song);
    $("#bg").style.backgroundImage = "url('" + (song.cover || ("https://i.ytimg.com/vi/" + song.id + "/hqdefault.jpg")) + "')";
    $("#intro-title").textContent = titleOf(song);
    $("#intro-artist").textContent = artistOf(song);
    $("#intro-count").textContent = "";
    $("#home").hidden = true;
    $("#intro").hidden = false;
    report();
    Promise.all([
      api("/api/songs/" + song.id + "/lyrics").catch(function () { return ""; }),
      api("/api/songs/" + song.id + "/alignment").catch(function () { return null; })
    ]).then(function (r) {
      if (st.song !== song) return;
      stage.setLrc(r[0]);
      if (r[1]) stage.setAlignment(r[1]);
      setSource(0);
      intro(song);
    });
  }

  function setSource(at) {
    audio.src = "/api/songs/" + st.song.id + "/mix?name=" + st.mix;
    audio.load();
    var go = function () {
      audio.removeEventListener("loadedmetadata", go);
      if (at) audio.currentTime = at;
      if (st.want) audio.play().catch(blocked);       // pausaram enquanto carregava: fica pausado
    };
    audio.addEventListener("loadedmetadata", go);
  }

  function intro(song) {
    st.phase = "intro";
    var n = INTRO_SECONDS;
    $("#intro-count").textContent = n;
    st.introTimer = setInterval(function () {
      n -= 1;
      if (st.song !== song) return clearInterval(st.introTimer);
      if (n > 0) { $("#intro-count").textContent = n; return; }
      startNow();
    }, 1000);
  }
  function startNow() {
    clearInterval(st.introTimer);
    $("#intro").hidden = true;
    st.phase = "playing";
    st.want = true;
    audio.play().catch(blocked);
    report();
  }

  function blocked(err) {
    if (err && err.name === "NotAllowedError") {         // navegador barrou o som: pede um toque
      st.unlocked = false;
      $("#unlock").hidden = false;
      $("#unlock-btn").focus();
    } else if (err && err.name !== "AbortError") {
      toast("Não consegui tocar: " + err.message);
    }
  }

  function stop() {
    hideScore();
    clearInterval(st.introTimer);
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    st.song = null;
    st.want = false;
    $("#clock").textContent = "";
    $("#progress i").style.width = "0";
    showHome();
    report();
  }

  // Fim da música (ou "pular"): toca a próxima que pediram pelo celular; sem próxima, volta à biblioteca.
  function advance() {
    api("/api/tv/next/take", { json: {} }).then(function (r) {
      var s = r.song_id && st.songs.filter(function (x) { return x.id === r.song_id; })[0];
      if (s) open(s); else stop();
    }).catch(stop);
  }
  audio.addEventListener("ended", showScore);

  /* ----------------------------------- nota ----------------------------------- */
  // A música terminou (cantaram até o fim): a nota sobe de 0 até o valor e fica uns segundos na
  // tela; depois vem a próxima música. Pular ou parar no meio não mostra nota.
  // POR ENQUANTO a nota é sorteada (sempre alta): a TV não ouve o cantor. Quando houver nota de
  // verdade (microfone do celular ou ligado no PC), é só trocar o que pickScore() devolve.
  var SCORE_COUNT_MS = 3500, SCORE_HOLD_MS = 4500, SHOW_HOLD_MS = 8000;      // 98+: tempo da plateia de show
  var forced = /[?&]nota=(\d+)/.exec(location.search);                      // tv.html?nota=100: para testar
  function pickScore() { if (forced) return Math.min(100, +forced[1]); return 85 + Math.floor(Math.random() * 16); }      // 85 a 100
  function scoreSay(n) { return n >= 98 ? "Perfeito!" : n >= 93 ? "Arrasou!" : n >= 89 ? "Mandou muito bem!" : "Mandou bem!"; }
  function showScore() {
    if (!st.song) return advance();
    var song = st.song, target = pickScore(), t0 = Date.now(), box = $("#score"), num = $("#score-num");
    st.phase = "score";
    st.want = false;
    report();
    $("#score-title").textContent = titleOf(song);
    $("#score-say").textContent = scoreSay(target);
    num.textContent = "0";
    box.className = "";
    box.hidden = false;
    fx.roll();
    function tick() {
      if (st.phase !== "score" || st.song !== song) return;
      var u = Math.min(1, (Date.now() - t0) / SCORE_COUNT_MS);
      num.textContent = Math.round(target * (1 - Math.pow(1 - u, 3)));      // rápido no começo, freia no fim
      if (u < 1) return requestAnimationFrame(tick);
      box.className = "done";
      fx.cheer(target);
      if (target >= 100) confetti.start();
      st.scoreTimer = setTimeout(advance, target >= 98 ? SHOW_HOLD_MS : SCORE_HOLD_MS);
    }
    requestAnimationFrame(tick);
  }
  function hideScore() {
    clearTimeout(st.scoreTimer);
    fx.stop();
    confetti.stop();
    $("#score").hidden = true;
  }

  /* ------------------------ rufar de tambores e aplausos ------------------------ */
  // Gravações de domínio público (Wikimedia Commons) em web/sons/: enquanto a nota sobe toca um
  // rufar que cresce e termina num prato bem quando o número fixa (rufar.mp3 tem o prato aos 3,5 s
  // = SCORE_COUNT_MS); aí entram os aplausos.
  var fx = (function () {
    var ctx = null, buf = {}, out = null;
    function init() {                       // chamado no toque inicial (o navegador exige um gesto)
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!ctx) {
        ctx = new AC();
        ["rufar", "aplausos", "show", "show100"].forEach(function (n) {
          fetch("sons/" + n + ".mp3").then(function (r) { return r.arrayBuffer(); })
            .then(function (a) { return new Promise(function (ok, no) { ctx.decodeAudioData(a, ok, no); }); })
            .then(function (b) { buf[n] = b; }).catch(function () {});
        });
      }
      if (ctx.state === "suspended") ctx.resume();
    }
    function play(n, stopOld, vol) {
      if (!ctx || !buf[n]) return;
      if (stopOld) stop();
      if (!out) { out = ctx.createGain(); out.gain.value = 0.8; out.connect(ctx.destination); }
      var s = ctx.createBufferSource();
      s.buffer = buf[n];
      var g = ctx.createGain();
      g.gain.value = vol || 1;
      s.connect(g);
      g.connect(out);
      s.start();
    }
    function stop() { if (out) { out.disconnect(); out = null; } }
    return {
      init: init,
      roll: function () { play("rufar", true); },
      // Quanto maior a nota, maior a plateia (o prato do rufar ainda está soando). Sem o arquivo
      // de show carregado, ficam as palmas comuns.
      cheer: function (n) {
        var big = n >= 100 ? "show100" : n >= 98 ? "show" : "";
        if (big && buf[big]) play(big, false); else play("aplausos", false, n >= 93 ? 1 : 0.5);
      },
      stop: stop
    };
  })();

  /* ------------------------------ confete (nota 100) ------------------------------ */
  var confetti = (function () {
    var box = $("#confetti"), g = box.getContext("2d"), bits = [], raf = 0, last = 0;
    var COLORS = ["#7db4ff", "#ff5c93", "#f5f0ff", "#ffd166", "#7ee0a8"];
    function frame(now) {
      var dt = Math.min(0.05, (now - last) / 1000), alive = false;
      last = now;
      g.clearRect(0, 0, box.width, box.height);
      bits.forEach(function (b) {
        b.y += b.v * dt; b.x += Math.sin(b.a) * 40 * dt; b.a += b.w * dt;
        if (b.y > box.height + 20) return;
        alive = true;
        g.save();
        g.translate(b.x, b.y); g.rotate(b.a); g.scale(1, Math.cos(b.a * 1.7));
        g.fillStyle = b.c; g.fillRect(-b.s / 2, -b.s / 4, b.s, b.s / 2);
        g.restore();
      });
      raf = alive ? requestAnimationFrame(frame) : 0;
    }
    function stop() { cancelAnimationFrame(raf); raf = 0; bits = []; g.clearRect(0, 0, box.width, box.height); }
    return {
      start: function () {
        stop();
        box.width = 1280; box.height = 720;               // esticado pelo CSS: leve para a TV
        for (var i = 0; i < 150; i++) bits.push({ x: Math.random() * 1280, y: -20 - Math.random() * 900, v: 190 + Math.random() * 170,
          a: Math.random() * 6, w: 1 + Math.random() * 4, s: 12 + Math.random() * 12, c: COLORS[i % COLORS.length] });
        last = performance.now();
        raf = requestAnimationFrame(frame);
      },
      stop: stop
    };
  })();
  audio.addEventListener("error", function () {
    if (!st.song || !audio.getAttribute("src")) return;
    toast("Não consegui carregar o áudio desta música");
    setTimeout(stop, 2500);
  });

  /* --------------------------------- comandos ---------------------------------- */
  // O atraso vale para todas as músicas e fica salvo: enquanto não for zero, aparece no rodapé
  // (mudado sem querer nas setas, parecia que a letra estava fora de sincronia).
  var hintText = $("#hint").textContent;
  function showDelay() {
    $("#hint").textContent = st.delay
      ? "Letra ajustada em " + (st.delay > 0 ? "+" : "") + st.delay.toFixed(1).replace(".", ",") + " s · tecla 0: zerar"
      : hintText;
  }
  showDelay();
  function command(ev) {
    var c = ev.cmd, v = ev.value;
    if (c === "open") {
      var s = st.songs.filter(function (x) { return x.id === v; })[0];
      if (s) return open(s);
      return refresh().then(function () {       // adicionada agora há pouco: recarrega e tenta
        open(st.songs.filter(function (x) { return x.id === v; })[0]);
      });
    }
    if (c === "delay") {
      st.delay = v === 0 ? 0 : Math.max(-3, Math.min(3, Math.round((st.delay + (+v || 0)) * 100) / 100));
      store("tvDelay", st.delay);
      showDelay();
      return toast("Atraso da letra: " + (st.delay > 0 ? "+" : "") + st.delay.toFixed(1) + " s");
    }
    if (!st.song) return;
    if (st.phase === "score" && c !== "stop" && c !== "skip") return;      // a música já acabou
    if (c === "toggle") c = st.want ? "pause" : "play";
    if (c === "play") {
      if (st.phase === "intro") return startNow();
      st.want = true;
      audio.play().catch(blocked);
      report();
    } else if (c === "pause") {
      st.want = false;
      audio.pause();
      toast("Pausado");
      report();
    } else if (c === "stop") {
      stop();
    } else if (c === "skip") {
      advance();
    } else if (c === "restart") {
      audio.currentTime = 0;
    } else if (c === "seek") {
      audio.currentTime = Math.max(0, audio.currentTime + (+v || 0));
    } else if (c === "mix" && audio.getAttribute("src") && v !== st.mix && (v === "karaoke" || v === "guide" || v === "original")) {
      st.mix = v;
      setSource(audio.currentTime);
      report();
      toast(v === "guide" ? "Voz guia ligada" : v === "original" ? "Música original" : "Sem voz guia");
    }
  }

  /* -------------------------------- dados / eventos ------------------------------- */
  function refresh() {
    return api("/api/songs").then(function (songs) {
      var selId = st.list[st.sel] && st.list[st.sel].id;
      st.songs = songs;
      var list = songs.filter(inTab);
      for (var i = 0; i < list.length; i++) if (list[i].id === selId) st.sel = i;
      if (st.phase === "home") renderSongs();
    }).catch(function () {});
  }
  var soon = 0;
  function refreshSoon() { clearTimeout(soon); soon = setTimeout(refresh, 800); }
  // Progresso: só troca o texto da música que andou (baixar a biblioteca a cada evento pesava).
  function onProgress(ev) {
    if (st.phase !== "home") return;
    var s = st.songs.filter(function (x) { return x.id === ev.id; })[0];
    var el = document.querySelector('[data-prog="' + ev.id + '"]');
    if (!s || !el || s.status !== ev.status) return refreshSoon();
    s.progress = ev.progress; s.eta = ev.eta; s.ahead = ev.ahead; s.mvsep = ev.mvsep;
    el.textContent = K.describeShort(s);
  }

  /* ---------------------------------- início ---------------------------------- */
  function unlock() {
    if (st.unlocked) return;
    st.unlocked = true;
    fx.init();
    $("#unlock").hidden = true;
    var at = st.song ? audio.currentTime : 0;        // som barrado no meio da música: continua dali
    // "abençoa" o elemento de áudio com um gesto: alguns navegadores só liberam assim
    audio.src = SILENT;
    var p = audio.play();
    if (p && p.catch) p.catch(function () {});
    var el = document.documentElement, fs = el.requestFullscreen || el.webkitRequestFullscreen;
    if (fs) { try { var r = fs.call(el); if (r && r.catch) r.catch(function () {}); } catch (e) { /* sem tela cheia */ } }
    if (st.song) { st.phase = "playing"; st.want = true; $("#intro").hidden = true; setSource(at); }
    else if (st.pending) { var s = st.pending; st.pending = null; open(s); }
  }
  $("#unlock-btn").addEventListener("click", unlock);
  document.addEventListener("keydown", function (e) {
    var k = e.key || "", code = e.keyCode;
    var ok = k === "Enter" || k === " " || code === 13;
    var back = k === "Escape" || k === "Backspace" || k === "GoBack" || k === "BrowserBack" || code === 461 || code === 10009;
    if (!st.unlocked) { if (ok) { e.preventDefault(); unlock(); } return; }
    if (st.phase === "home") {
      if (k === "ArrowDown" || code === 40) { e.preventDefault(); arrow(0, 1); }
      else if (k === "ArrowUp" || code === 38) { e.preventDefault(); arrow(0, -1); }
      else if (k === "ArrowRight" || code === 39) { e.preventDefault(); arrow(1, 0); }
      else if (k === "ArrowLeft" || code === 37) { e.preventDefault(); arrow(-1, 0); }
      else if (ok) { e.preventDefault(); if (st.onTabs) arrow(0, 1); else if (!e.repeat) open(st.list[st.sel]); }
      return;
    }
    if (st.phase === "score") {          // OK segue para a próxima; Voltar vai para a biblioteca
      if (ok) { e.preventDefault(); advance(); } else if (back) { e.preventDefault(); stop(); }
      return;
    }
    if (ok || k === "MediaPlayPause") { e.preventDefault(); command({ cmd: "toggle" }); }
    else if (back || k === "MediaStop") { e.preventDefault(); stop(); }
    else if (k === "ArrowRight" || code === 39) command({ cmd: "seek", value: 10 });
    else if (k === "ArrowLeft" || code === 37) command({ cmd: "seek", value: -10 });
    else if (k === "ArrowUp" || code === 38) { if (!e.repeat) command({ cmd: "delay", value: 0.1 }); }   // segurar não acumula
    else if (k === "ArrowDown" || code === 40) { if (!e.repeat) command({ cmd: "delay", value: -0.1 }); }
    else if (k === "0") command({ cmd: "delay", value: 0 });
  });

  // O endereço dos celulares muda se o túnel cair e voltar: troca o QR code quando isso acontece.
  var qrUrl = null;
  function refreshQr() {
    api("/api/tv").then(function (t) {
      if (t.url === qrUrl) return;
      qrUrl = t.url;
      $("#qr").src = $("#qr-small").src = "/api/qr.svg?_=" + Date.now();
    }).catch(function () {});
  }
  refreshQr();
  setInterval(refreshQr, 10000);
  showHome();
  K.listen({
    status: refreshSoon, deleted: refreshSoon,
    progress: onProgress,
    tv_cmd: command
  }, refresh);
  refresh();
  report();
  setInterval(report, 20000);         // sinal de vida: os celulares sabem que há uma TV ligada
  setInterval(refresh, 30000);
  requestAnimationFrame(frame);
})();
