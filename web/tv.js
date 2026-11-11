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
    songs: [], list: [], genre: null, sel: 0, unlocked: false,   // list = músicas da aba de gênero atual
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

  function renderSongs() {
    if (st.genre != null && !st.songs.some(function (s) { return (s.genre || "") === st.genre; })) st.genre = null;
    $("#genres").innerHTML = K.genreTabs(st.songs, st.genre);
    var list = st.list = st.songs.filter(function (s) { return K.inGenre(s, st.genre); });
    st.sel = Math.max(0, Math.min(list.length - 1, st.sel));
    $("#songs").innerHTML = list.length ? list.map(function (s, i) {
      var sub = playable(s) ? artistOf(s) + (s.duration ? " · " + K.fmtTime(s.duration) : "")
        : s.status === "ready" ? "Sem letra ainda" : K.describe(s);
      return '<li data-i="' + i + '" class="' + (i === st.sel ? "sel " : "") + (playable(s) ? "" : "busy") +
        '"><img src="' + K.esc(thumb(s)) + '" alt=""><div class="txt"><div class="t">' + K.esc(titleOf(s)) +
        '</div><div class="s"' + (K.ACTIVE.indexOf(s.status) >= 0 ? ' data-prog="' + K.esc(s.id) + '"' : "") + ">" + K.esc(sub) + "</div></div></li>";
    }).join("") : '<li class="empty">Nenhuma música ainda. Leia o QR code e adicione a primeira!</li>';
    var el = $("#songs .sel");
    if (el && el.scrollIntoView) el.scrollIntoView(false);
  }
  // ← → no controle: troca a aba de gênero
  function moveGenre(d) {
    var tabs = [null].concat(K.genres(st.songs));
    if (tabs.length < 2) return;
    var i = tabs.indexOf(st.genre);
    st.genre = tabs[(i + d + tabs.length) % tabs.length];
    st.sel = 0;
    renderSongs();
    $("#songs").scrollTop = 0;
  }
  $("#genres").addEventListener("click", function (e) {
    var g = e.target.getAttribute("data-g");
    if (g == null) return;
    st.genre = g === "*" ? null : g;
    st.sel = 0;
    renderSongs();
  });
  function move(d) {
    if (!st.list.length) return;
    st.sel = Math.max(0, Math.min(st.list.length - 1, st.sel + d));
    var items = $("#songs").children;
    for (var i = 0; i < items.length; i++) items[i].classList.toggle("sel", i === st.sel);
    var el = items[st.sel];
    if (el) {      // mantém o item escolhido visível sem depender de scrollIntoView({block})
      var box = $("#songs");
      if (el.offsetTop < box.scrollTop) box.scrollTop = el.offsetTop - 8;
      else if (el.offsetTop + el.offsetHeight > box.scrollTop + box.clientHeight) box.scrollTop = el.offsetTop + el.offsetHeight - box.clientHeight + 8;
    }
  }
  $("#songs").addEventListener("click", function (e) {
    var li = e.target;
    while (li && li.tagName !== "LI") li = li.parentNode;
    if (!li || li.getAttribute("data-i") == null) return;
    st.sel = +li.getAttribute("data-i");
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
  var SCORE_COUNT_MS = 3500, SCORE_HOLD_MS = 4500;
  function pickScore() { return 85 + Math.floor(Math.random() * 16); }      // 85 a 100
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
      fx.cheer();
      st.scoreTimer = setTimeout(advance, SCORE_HOLD_MS);
    }
    requestAnimationFrame(tick);
  }
  function hideScore() {
    clearTimeout(st.scoreTimer);
    fx.stop();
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
        ["rufar", "aplausos"].forEach(function (n) {
          fetch("sons/" + n + ".mp3").then(function (r) { return r.arrayBuffer(); })
            .then(function (a) { return new Promise(function (ok, no) { ctx.decodeAudioData(a, ok, no); }); })
            .then(function (b) { buf[n] = b; }).catch(function () {});
        });
      }
      if (ctx.state === "suspended") ctx.resume();
    }
    function play(n, stopOld) {
      if (!ctx || !buf[n]) return;
      if (stopOld) stop();
      if (!out) { out = ctx.createGain(); out.gain.value = 0.8; out.connect(ctx.destination); }
      var s = ctx.createBufferSource();
      s.buffer = buf[n];
      s.connect(out);
      s.start();
    }
    function stop() { if (out) { out.disconnect(); out = null; } }
    return {
      init: init,
      roll: function () { play("rufar", true); },
      cheer: function () { play("aplausos", false); },      // o prato do rufar ainda está soando
      stop: stop
    };
  })();
  audio.addEventListener("error", function () {
    if (!st.song || !audio.getAttribute("src")) return;
    toast("Não consegui carregar o áudio desta música");
    setTimeout(stop, 2500);
  });

  /* --------------------------------- comandos ---------------------------------- */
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
      st.delay = Math.round((st.delay + (+v || 0)) * 100) / 100;
      store("tvDelay", st.delay);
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
      var list = songs.filter(function (s) { return K.inGenre(s, st.genre); });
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
    el.textContent = K.describe(s);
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
      if (k === "ArrowDown" || code === 40) { e.preventDefault(); move(1); }
      else if (k === "ArrowUp" || code === 38) { e.preventDefault(); move(-1); }
      else if (k === "ArrowRight" || code === 39) { e.preventDefault(); moveGenre(1); }
      else if (k === "ArrowLeft" || code === 37) { e.preventDefault(); moveGenre(-1); }
      else if (ok) { e.preventDefault(); open(st.list[st.sel]); }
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
    else if (k === "ArrowUp" || code === 38) command({ cmd: "delay", value: 0.1 });
    else if (k === "ArrowDown" || code === 40) command({ cmd: "delay", value: -0.1 });
  });

  $("#qr").src = $("#qr-small").src = "/api/qr.svg";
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
