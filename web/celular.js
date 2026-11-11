/* Celular: escolher uma música da biblioteca para cantar na TV, ou buscar e adicionar uma nova
   (ela é preparada no PC e aparece pronta na biblioteca). */
(function () {
  "use strict";
  var K = window.K, api = K.api, esc = K.esc;
  function $(s) { return document.querySelector(s); }

  var library = [], results = [], tv = { song_id: null, playing: false, alive: false };
  var genreTab = null;                         // null = Todas; "" = sem gênero
  var moreOpen = false;                        // área de controles aberta? (lembrada neste celular)
  var syncOpen = false;                        // ajuste de atraso da letra: raro, sempre começa fechado
  try { moreOpen = localStorage.getItem("kmore") === "1"; } catch (e) { /* janela anônima */ }

  function msg(text, bad) {
    $("#msg").textContent = text || "";
    $("#msg").style.color = bad ? "#ff7a7a" : "";
  }
  function titleOf(s) { return s.track || s.title || "Música"; }
  function artistOf(s) { return s.artist || (s.channel || "").replace(/ - Topic$/, ""); }
  function thumb(s) { return s.cover || s.thumbnail || ("https://i.ytimg.com/vi/" + s.id + "/mqdefault.jpg"); }
  function byId(id) { return library.filter(function (s) { return s.id === id; })[0]; }
  function playable(s) { return s.status === "ready" && !s.needs_lyrics; }

  /* ---------------------------------- biblioteca ---------------------------------- */
  function renderLibrary() {
    var q = $("#q").value.trim().toLowerCase();
    var busy = !!(tv.song_id && byId(tv.song_id));
    $("#clear").hidden = !q && $("#found").hidden;
    if (genreTab != null && !library.some(function (s) { return (s.genre || "") === genreTab; })) genreTab = null;
    $("#genre-tabs").innerHTML = q ? "" : K.genreTabs(library, genreTab);      // digitando: procura em todas
    var list = library.filter(function (s) {
      return q ? (s.title + " " + (s.artist || "") + " " + (s.channel || "")).toLowerCase().indexOf(q) >= 0
        : K.inGenre(s, genreTab);
    });
    $("#library").innerHTML = list.map(function (s) {
      var ok = playable(s), on = tv.song_id === s.id, pos = (tv.next || []).indexOf(s.id);
      var state = on ? "Tocando na TV" : pos >= 0 ? (pos ? (pos + 1) + "ª da sequência" : "É a próxima")
        : ok ? "" : s.status === "ready" ? "Sem letra ainda"
        : s.status === "error" ? "Não deu certo" : K.describe(s);
      var id = esc(s.id), acts = "";
      if (ok && !on) {
        // nada tocando: "Cantar" abre na hora; com alguém cantando: escolher entre trocar e esperar a vez
        acts = !busy ? '<button class="btn small primary" data-id="' + id + '" data-act="now">Cantar</button>'
          : (pos < 0 ? '<button class="btn small primary" data-id="' + id + '" data-act="next">Próxima</button>' : "") +
            '<button class="btn small" data-id="' + id + '" data-act="now">Trocar agora</button>';
      }
      return '<li class="card ' + (on || pos >= 0 ? "mine " : "") + (ok && !on && busy && pos < 0 ? "two" : "") + '"><img loading="lazy" src="' + esc(thumb(s)) + '" alt=""><div><div class="t">' +
        esc(titleOf(s)) + '</div><div class="sub">' + esc(artistOf(s)) + (s.duration ? " · " + K.fmtTime(s.duration) : "") +
        "</div>" + (state ? '<div class="state ' + (on || pos >= 0 ? "ok" : s.status === "error" ? "bad" : "") + '"' +
          (K.ACTIVE.indexOf(s.status) >= 0 ? ' data-prog="' + id + '"' : "") + ">" + esc(state) + "</div>" : "") +
        '</div><div class="actions">' + acts + "</div></li>";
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

  $("#library").addEventListener("click", function (e) {
    var id = e.target.getAttribute("data-id");
    if (!id) return;
    if (e.target.getAttribute("data-act") === "next") {
      return api("/api/tv/next", { json: { song_id: id } }).then(function () {
        msg("Entrou na sequência: toca quando a atual terminar.");
        refresh();
      }).catch(function (err) { msg(err.message, true); });
    }
    api("/api/tv/command", { json: { cmd: "open", value: id } }).then(function () {
      msg(tv.alive ? "Mandei para a TV!" : "Mandei, mas não achei nenhuma TV aberta. Abra o endereço do karaokê na TV.", !tv.alive);
    }).catch(function (err) { msg(err.message, true); });
  });

  // Voltar da busca para a biblioteca inteira
  function clearSearch() {
    $("#q").value = "";
    $("#found").hidden = true;
    results = [];
    msg("");
    renderLibrary();
    window.scrollTo(0, 0);
  }
  $("#clear").addEventListener("click", clearSearch);
  $("#back").addEventListener("click", clearSearch);

  /* ------------------------------------- busca ------------------------------------- */
  $("#search").addEventListener("submit", function (e) {
    e.preventDefault();
    var q = $("#q").value.trim();
    if (!q) return;
    $("#q").blur();
    msg("Buscando…");
    $("#found").hidden = true;
    api("/api/search?mode=all&q=" + encodeURIComponent(q)).then(function (data) {
      results = data.results.filter(function (r) { return !r.hidden; }).slice(0, 10);
      msg(results.length ? "" : "Nada encontrado. Tente outro nome.");
      $("#found").hidden = !results.length;
      renderResults();
      renderLibrary();
    }).catch(function (err) { msg("Erro na busca: " + err.message, true); });
  });
  function renderResults() {
    $("#results").innerHTML = results.map(function (r, i) {
      var have = byId(r.id);
      return '<li class="card"><img src="' + esc(r.thumbnail) + '" alt=""><div><div class="t">' + esc(r.title) +
        '</div><div class="sub">' + esc(r.artist || r.channel || "") + (r.duration ? " · " + K.fmtTime(r.duration) : "") +
        "</div>" + (have ? '<div class="state ok"' + (have.status === "ready" ? ">Já está na biblioteca" : ' data-prog="' + esc(have.id) + '">' + esc(K.describe(have))) + "</div>" : "") +
        '</div><div class="actions">' + (have ? "" : '<button class="btn small primary" data-r="' + i + '">Adicionar</button>') + "</div></li>";
    }).join("");
  }
  $("#results").addEventListener("click", function (e) {
    var i = e.target.getAttribute("data-r");
    if (i == null) return;
    var r = results[+i], btn = e.target;
    btn.disabled = true;
    btn.textContent = "Adicionando…";
    api("/api/songs", { json: { url: r.url, title: r.title, artist: r.artist || undefined, track: r.track || undefined,
                                channel: r.channel || undefined, duration: r.duration || undefined } })
      .then(function () {
        msg("Adicionada! Ela aparece na biblioteca quando ficar pronta (o tempo aparece lá).");
        refresh();
      }).catch(function (err) {
        btn.disabled = false;
        btn.textContent = "Adicionar";
        msg(err.message, true);
      });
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
    for (var i = 0; i < els.length; i++) els[i].textContent = K.describe(s);
  }
  K.listen({ status: refreshSoon, progress: onProgress, deleted: refreshSoon, tv: refresh }, refresh);
  refresh();
  setInterval(refresh, 30000);
})();
