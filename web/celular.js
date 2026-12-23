/* Celular: escolher uma música da biblioteca para cantar na TV, ou buscar e adicionar uma nova
   (ela é preparada no PC e aparece pronta na biblioteca). */
(function () {
  "use strict";
  var K = window.K, api = K.api, esc = K.esc;
  function $(s) { return document.querySelector(s); }

  var library = [], results = [], tv = { song_id: null, playing: false, alive: false };
  var genreTab = "Sertanejo";                  // aba ao abrir; null = Todas; "" = sem gênero
  var moreOpen = false;                        // área de controles aberta? (lembrada neste celular)
  var syncOpen = false;                        // ajuste de atraso da letra: raro, sempre começa fechado
  try { moreOpen = localStorage.getItem("kmore") === "1"; } catch (e) { /* janela anônima */ }

  // Aviso que flutua embaixo (a lista pode estar rolada) e some sozinho.
  var msgTimer = 0;
  function msg(text, bad) {
    clearTimeout(msgTimer);
    $("#msg").textContent = text || "";
    $("#msg").className = bad ? "bad" : "";
    if (text) msgTimer = setTimeout(function () { $("#msg").textContent = ""; }, 5000);
  }
  function titleOf(s) { return s.track || s.title || "Música"; }
  function artistOf(s) { return s.artist || (s.channel || "").replace(/ - Topic$/, ""); }
  function thumb(s) { return s.cover || s.thumbnail || ("https://i.ytimg.com/vi/" + s.id + "/mqdefault.jpg"); }
  function byId(id) { return library.filter(function (s) { return s.id === id; })[0]; }
  function playable(s) { return s.status === "ready" && !s.needs_lyrics; }

  // Pular ou parar a música de quem está cantando pede um segundo toque (em até 4 s).
  var armed = null, armTimer = 0;
  function confirmTap(key, text) {
    clearTimeout(armTimer);
    if (armed === key) { armed = null; msg(""); return true; }
    armed = key;
    msg(text);
    armTimer = setTimeout(function () { armed = null; msg(""); }, 4000);
    return false;
  }

  /* ---------------------------------- biblioteca ---------------------------------- */
  function tileHtml(v) {
    var id = esc(v.id);
    var title = esc(v.title);
    var sub = esc(v.sub);
    var img = esc(v.img);
    var state = esc(v.state);
    var tone = esc(v.tone);
    var classes = 'tile';
    var disabled = '';
    var stateHtml = '';
    var dataProg = '';

    if (v.on) {
      classes += ' on';
    }
    if (!v.playable) {
      classes += ' off';
      disabled = ' disabled';
    }
    if (state !== '') {
      if (v.prog) {
        dataProg = ' data-prog="' + id + '"';
      }
      var stateClasses = 'state';
      if (tone !== '') {
        stateClasses += ' ' + tone;
      }
      stateHtml = '<span class="' + stateClasses + '"' + dataProg + '>' + state + '</span>';
    }

    return '<li class="' + classes + '"><button type="button" data-id="' + id + '"' + disabled + '><img loading="lazy" src="' + img + '" alt=""><span class="txt"><span class="t">' + title + '</span><span class="sub">' + sub + '</span></span>' + stateHtml + '</button></li>';
  }

  function renderLibrary() {
    var q = $("#q").value.trim().toLowerCase();
    $("#clear").hidden = !q;
    if (library.length && genreTab != null && !library.some(function (s) { return (s.genre || "") === genreTab; })) {
      var first = K.genres(library)[0];
      genreTab = first == null ? null : first;
    }
    $("#genre-tabs").innerHTML = q ? "" : K.genreTabs(library, genreTab, true);      // digitando: procura em todas
    var list = library.filter(function (s) {
      return q ? (s.title + " " + (s.artist || "") + " " + (s.channel || "")).toLowerCase().indexOf(q) >= 0
        : K.inGenre(s, genreTab);
    });
    $("#library").innerHTML = list.map(function (s) {
      var ok = playable(s), on = tv.song_id === s.id, pos = (tv.next || []).indexOf(s.id);
      return tileHtml({
        id: s.id, title: titleOf(s), img: thumb(s), playable: ok, on: on || pos >= 0,
        sub: artistOf(s),
        state: on ? "Tocando na TV" : pos >= 0 ? (pos ? (pos + 1) + "ª da sequência" : "É a próxima")
          : ok ? "" : s.status === "ready" ? "Sem letra ainda"
          : s.status === "error" ? "Não deu certo" : K.describeShort(s),
        tone: on || pos >= 0 ? "ok" : s.status === "error" ? "bad" : "",
        prog: K.ACTIVE.indexOf(s.status) >= 0
      });
    }).join("") || '<li class="muted small">' + (q ? "Nenhuma na biblioteca com esse nome. Toque em Buscar para adicionar." : "Nenhuma música ainda. Busque acima.") + "</li>";
  }
  $("#q").addEventListener("input", renderLibrary);

  // Mini-player no topo: 3 botões sempre à mão; o resto abre no "⋯".
  function renderNow() {
    var s = tv.song_id && byId(tv.song_id);
    var next = (tv.next || []).map(byId).filter(Boolean);
    $("#now").className = moreOpen ? "open" : "";      // aberto, o painel é alto: rola junto com a página
    var nextHtml = next.length ? '<div class="next"><b>A seguir</b>' + next.map(function (n) {
      return "<div><span>" + esc(titleOf(n)) + '</span><button data-rm="' + esc(n.id) + '" title="Tirar da sequência">✕</button></div>';
    }).join("") + "</div>" : "";
    if (!s) {
      $("#now").innerHTML = nextHtml ? '<div class="player">' + nextHtml + "</div>" : "";
      return;
    }
    $("#now").innerHTML = '<div class="player"><div class="head"><div class="info"><div class="label">' +
      (tv.playing ? "Tocando na TV" : "Pausada na TV") + '</div><div class="t">' + esc(titleOf(s)) + "</div></div>" +
      '<button class="ic main" data-cmd="toggle" title="Tocar/Pausar">' + (tv.playing ? "❚❚" : "▶") + "</button>" +
      '<button class="ic" data-cmd="skip" title="Pular para a próxima">⏭</button>' +
      '<button class="ic more" data-more title="' + (moreOpen ? "Fechar controles" : "Mais controles") + '">' + (moreOpen ? "▴" : "▾") + "</button></div>" +
      '<div class="extra"' + (moreOpen ? "" : " hidden") + ">" +
      '<button data-cmd="seek" data-v="-10">−10 s</button><button data-cmd="seek" data-v="10">+10 s</button>' +
      '<button data-cmd="restart">Do início</button><button class="danger" data-cmd="stop">Parar</button>' +
      '<button class="guide' + (tv.mix === "guide" ? " on" : "") + '" data-guide role="switch" aria-checked="' + (tv.mix === "guide") +
      '"><span>Voz guia</span><i></i></button>' +
      '<button class="sync" data-sync aria-expanded="' + syncOpen + '"><span>Letra fora de tempo com o som?</span><span>' + (syncOpen ? "▴" : "▾") + "</span></button>" +
      (syncOpen ? '<button data-cmd="delay" data-v="-0.1">Letra antes</button><button data-cmd="delay" data-v="0.1">Letra depois</button>' : "") +
      "</div>" + nextHtml + "</div>";
  }
  $("#now").addEventListener("click", function (e) {
    var b = e.target;
    while (b && b !== this && b.tagName !== "BUTTON") b = b.parentNode;
    if (!b || b.tagName !== "BUTTON") return;
    if (b.getAttribute("data-more") != null) {
      moreOpen = !moreOpen;
      try { localStorage.setItem("kmore", moreOpen ? "1" : "0"); } catch (err) { /* sem armazenamento */ }
      return renderNow();
    }
    if (b.getAttribute("data-sync") != null) {
      syncOpen = !syncOpen;
      return renderNow();
    }
    if (b.getAttribute("data-guide") != null) {      // chave da voz guia: muda na hora, a TV confirma depois
      tv.mix = tv.mix === "guide" ? "karaoke" : "guide";
      renderNow();
      return api("/api/tv/command", { json: { cmd: "mix", value: tv.mix } }).catch(function (err) { msg(err.message, true); });
    }
    var rm = b.getAttribute("data-rm"), cmd = b.getAttribute("data-cmd"), v = b.getAttribute("data-v");
    if ((cmd === "skip" || cmd === "stop") && !confirmTap(cmd, "Tem gente cantando! Toque de novo para " + (cmd === "skip" ? "pular." : "parar."))) return;
    var p = rm ? api("/api/tv/next/remove", { json: { song_id: rm } }).then(refresh)
      : cmd ? api("/api/tv/command", { json: { cmd: cmd, value: v == null ? null : (isNaN(+v) ? v : +v) } }) : null;
    if (p) p.catch(function (err) { msg(err.message, true); });
  });
  $("#genre-tabs").addEventListener("click", function (e) {
    var g = e.target.getAttribute("data-g");
    if (g == null) return;
    genreTab = g === "*" ? null : g;
    renderLibrary();
  });

  /* ----------------------------------- janelas ------------------------------------ */
  // O "voltar" do celular fecha a janela em vez de sair da página.
  var sheet = null, chosen = null;
  function openSheet(el) {
    msg("");
    if (sheet === el) return;
    if (sheet) sheet.hidden = true; else history.pushState({ sheet: 1 }, "");
    sheet = el;
    el.hidden = false;
    document.body.style.overflow = "hidden";
    el.querySelector(".x").focus();
  }
  function hideSheet() {
    if (!sheet) return;
    if (sheet === $("#found")) { searchNo++; stopPreview(); }
    sheet.hidden = true;
    sheet = null;
    document.body.style.overflow = "";
  }
  function closeSheet() { if (sheet) { hideSheet(); history.back(); } }
  window.addEventListener("popstate", hideSheet);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeSheet(); });
  ["#found", "#choice"].forEach(function (id) {
    $(id).addEventListener("click", function (e) {
      if (e.target === this || e.target.getAttribute("data-close") != null) closeSheet();
    });
  });

  /* ------------------------------------ cantar ------------------------------------ */
  function singNow(id) {
    return api("/api/tv/command", { json: { cmd: "open", value: id } }).then(function () {
      msg(tv.alive ? "Mandei para a TV!" : "Mandei, mas não achei nenhuma TV aberta. Abra o endereço do karaokê na TV.", !tv.alive);
    }).catch(function (err) { msg(err.message, true); });
  }
  function singNext(id) {
    return api("/api/tv/next", { json: { song_id: id } }).then(function () {
      msg("Entrou na sequência: toca quando a atual terminar.");
      refresh();
    }).catch(function (err) { msg(err.message, true); });
  }
  $("#library").addEventListener("click", function (e) {
    var b = e.target;
    while (b && b !== this && b.tagName !== "BUTTON") b = b.parentNode;
    var id = b && b !== this && b.getAttribute("data-id");
    if (!id || tv.song_id === id) return;
    var now = tv.song_id && byId(tv.song_id);
    if (!now) return singNow(id);
    // tem gente cantando: escolher entre esperar a vez e trocar
    chosen = id;
    $("#choice-title").textContent = titleOf(byId(id));
    $("#choice-text").textContent = "Tem gente cantando “" + titleOf(now) + "”.";
    $("[data-choice=next]").hidden = (tv.next || []).indexOf(id) >= 0;
    openSheet($("#choice"));
  });
  $("#choice").addEventListener("click", function (e) {
    var c = e.target.getAttribute("data-choice");
    if (!c) return;
    closeSheet();
    if (c === "next") singNext(chosen); else singNow(chosen);
  });

  $("#clear").addEventListener("click", function () {
    $("#q").value = "";
    renderLibrary();
  });

  /* ------------------------------------- busca ------------------------------------- */
  var searchNo = 0, slowTimer = 0, showHidden = false, previewId = null;
  function loading(html) {
    $("#finding").innerHTML = html;
    $("#finding").hidden = !html;
  }
  function search(q) {
    var no = ++searchNo;
    clearTimeout(slowTimer);
    stopPreview();
    results = [];
    showHidden = false;
    renderResults();
    $("#found-title").textContent = q;
    loading('<div class="balls"><i></i><i></i><i></i></div><div><b>Procurando a música…</b><div class="muted" id="slow">Pode levar alguns segundos.</div></div>');
    slowTimer = setTimeout(function () {
      if (no === searchNo && $("#slow")) $("#slow").textContent = "Ainda procurando, não travou. Só mais um pouco.";
    }, 6000);
    api("/api/search?mode=all&q=" + encodeURIComponent(q)).then(function (data) {
      if (no !== searchNo) return;               // fechou a janela ou já buscou outra
      results = data.results;
      if (data.artist) $("#found-title").textContent = "Músicas de " + data.artist;
      loading(results.length ? "" : "<div><b>Não achei essa música.</b><div class=\"muted\">Tente com o nome do artista junto.</div></div>");
      if (results.length && !results.some(function (r) { return !r.hidden; })) showHidden = true;
      renderResults();
    }).catch(function (err) {
      if (no !== searchNo) return;
      loading('<div><b>A busca não funcionou.</b><div class="muted">' + esc(err.message) + '</div><button type="button" class="btn primary wide" data-retry>Tentar de novo</button></div>');
    });
  }
  $("#search").addEventListener("submit", function (e) {
    e.preventDefault();
    var q = $("#q").value.trim();
    if (!q) return;
    $("#q").blur();
    openSheet($("#found"));
    search(q);
  });
  $("#finding").addEventListener("click", function (e) {
    if (e.target.getAttribute("data-retry") != null) search($("#q").value.trim());
  });
  $("#more").addEventListener("click", function () { showHidden = !showHidden; renderResults(); });

  // Prévia: os primeiros segundos do áudio, repassados pelo PC (muita gravadora bloqueia o player do
  // YouTube fora do site). play() é chamado no próprio toque, senão o celular não deixa tocar.
  var audio = new Audio(), previewReady = false;
  function stopPreview() {
    previewId = null;
    previewReady = false;
    audio.pause();
    audio.removeAttribute("src");
  }
  function togglePreview(r) {
    var same = previewId === r.id;
    stopPreview();
    if (!same) {
      previewId = r.id;
      audio.src = "/api/clip/" + encodeURIComponent(r.id);
      var p = audio.play();
      if (p) p.catch(function () { /* o aviso sai no evento "error" */ });
    }
    renderResults();
  }
  audio.addEventListener("playing", function () { previewReady = true; renderResults(); });
  audio.addEventListener("timeupdate", function () {      // o trecho enviado acaba pouco depois
    if (previewId && audio.currentTime > 40) { stopPreview(); renderResults(); }
  });
  audio.addEventListener("ended", function () { stopPreview(); renderResults(); });
  audio.addEventListener("error", function () {
    if (!previewId) return;
    stopPreview();
    renderResults();
    msg("Não consegui tocar a prévia dessa. Dá para adicionar mesmo assim.", true);
  });
  var KIND = { live: "Ao vivo", video: "Clipe", other_version: "Cover ou outra versão", lyric_video: "Vídeo com letra" };
  function renderResults() {
    var hidden = results.filter(function (r) { return r.hidden; }).length;
    $("#results").innerHTML = results.map(function (r, i) {
      if (r.hidden && !showHidden) return "";
      var have = byId(r.id), on = previewId === r.id;
      var tags = (r.lyrics_match ? '<span class="good">♪ Letra sincronizada</span>' : "") +
        (KIND[r.kind] ? "<span>" + KIND[r.kind] + "</span>" : "");
      return '<li class="card two"><img src="' + esc(r.thumbnail) + '" alt=""><div><div class="t">' + esc(r.name || r.title) +
        '</div><div class="sub">' + esc(r.by || r.artist || r.channel || "") + (r.duration ? " · " + K.fmtTime(r.duration) : "") +
        "</div>" + (tags ? '<div class="tags">' + tags + "</div>" : "") +
        (have ? '<div class="state ok"' + (have.status === "ready" ? ">Já está na biblioteca" : ' data-prog="' + esc(have.id) + '">' + esc(K.describeShort(have))) + "</div>" : "") +
        '</div><div class="actions"><button class="btn small" data-p="' + i + '">' + (!on ? "▶ Ouvir" : previewReady ? "■ Parar" : "Carregando…") + "</button>" +
        (have ? "" : '<button class="btn small primary" data-r="' + i + '"' + (r.adding ? " disabled>Adicionando…" : ">Adicionar") + "</button>") + "</div></li>";
    }).join("");
    $("#more").hidden = !hidden || hidden === results.length;
    $("#more").textContent = showHidden ? "Esconder clipes, covers e outros" : "Mostrar mais " + hidden + ": clipes, covers e outros";
  }
  $("#results").addEventListener("click", function (e) {
    var p = e.target.getAttribute("data-p"), i = e.target.getAttribute("data-r");
    if (p != null) return togglePreview(results[+p]);
    if (i == null) return;
    var r = results[+i];
    r.adding = true;
    renderResults();
    api("/api/songs", { json: { url: r.url, title: r.title, artist: r.artist || undefined, track: r.track || undefined,
                                channel: r.channel || undefined, duration: r.duration || undefined } })
      .then(function () {
        msg("Adicionada! Veja em “Todas” quanto tempo falta.");
        return refresh();
      }).catch(function (err) { msg(err.message, true); })
      .then(function () { r.adding = false; renderResults(); });
  });

  /* ------------------------------------ dados ------------------------------------ */
  function refresh() {
    return Promise.all([api("/api/songs"), api("/api/tv")]).then(function (r) {
      library = r[0];
      tv = r[1];
      renderLibrary();
      renderNow();
      if (!$("#found").hidden) renderResults();
    }).catch(function (e) { msg("Sem conexão com o karaokê: " + e.message, true); });
  }
  var soon = 0;
  function refreshSoon() { clearTimeout(soon); soon = setTimeout(refresh, 1000); }
  // Progresso: só troca o texto da música que andou. Antes cada evento (~3 por segundo) fazia
  // cada celular baixar a biblioteca inteira de novo.
  function onProgress(ev) {
    var s = byId(ev.id), els = document.querySelectorAll('[data-prog="' + ev.id + '"]');
    if (!s || !els.length || s.status !== ev.status) return refreshSoon();
    s.progress = ev.progress; s.eta = ev.eta; s.ahead = ev.ahead; s.mvsep = ev.mvsep;
    for (var i = 0; i < els.length; i++) els[i].textContent = K.describeShort(s);
  }
  K.listen({ status: refreshSoon, progress: onProgress, deleted: refreshSoon, tv: refresh }, refresh);
  refresh();
  setInterval(refresh, 30000);
})();
