// Raid-meta methodology dialogs on player pages (rosters.render_raid_metas): clicking a meta badge or a meta's name
// in the table opens its <dialog id="meta-N">; × or a click on the backdrop closes it.
(function () {
  function open(id) {
    const d = document.getElementById(id);
    if (d && d.showModal && !d.open) d.showModal();
  }
  // Players list: a column head sorts the rows by that meta (best first, click again to reverse).
  function sortBy(head) {
    const grid = head.closest(".pgrid");
    if (!grid) return;
    const col = head.dataset.sort;
    const dir = head.dataset.dir === "desc" ? "asc" : "desc";
    grid.querySelectorAll(".pg-meta[data-sort], .pg-boss[data-sort]").forEach(function (h) { delete h.dataset.dir; });
    head.dataset.dir = dir;
    const rows = Array.prototype.slice.call(grid.querySelectorAll(".pg-row"));
    rows.sort(function (a, b) {
      const d = parseFloat(b.dataset["m" + col]) - parseFloat(a.dataset["m" + col]);
      return (dir === "desc" ? d : -d) || a.dataset.i - b.dataset.i;
    });
    const holder = grid.querySelector(".pg-rows") || grid; // the rows live in the panel
    rows.forEach(function (r) { holder.appendChild(r); });
  }
  // Players list: a boss percentage opens that player's dialog for the boss; the 32 dialogs of a player live in their own file, fetched once.
  const loaded = {};
  function openBoss(cell) {
    const id = cell.dataset.bm, src = cell.dataset.src;
    if (document.getElementById(id)) return open(id);
    loaded[src] = loaded[src] || fetch(src).then(function (r) { return r.text(); }).then(function (h) { document.body.insertAdjacentHTML("beforeend", h); });
    loaded[src].then(function () { open(id); });
  }
  // Players list: the toggle above the grid chooses the columns (Metas / Boss); the sort restarts with the new columns.
  function setView(btn) {
    const grid = btn.closest(".pgrid");
    if (!grid || btn.disabled) return;
    // Boss and Primes are the same table with another set of columns: data-view stays "boss", data-kind tells which.
    const v = btn.dataset.view;
    grid.dataset.view = v === "primes" ? "boss" : v;
    grid.dataset.kind = v === "primes" ? "primes" : "boss";
    grid.querySelectorAll(".pg-toggle button").forEach(function (b) { b.setAttribute("aria-pressed", b.dataset.view === btn.dataset.view ? "true" : "false"); });
    const sc = grid.querySelector(".pg-scroll");
    if (sc) { sc.scrollLeft = 0; sc.style.setProperty("--sl", "0px"); }
  }
  // The panel behind the rows is drawn by a sticky frame as wide as the visible part of the table (see .pg-rows::before), so its left corners stay when the table scrolls.
  function syncWidth(sc) { sc.style.setProperty("--sw", sc.clientWidth + "px"); }
  document.querySelectorAll(".pg-scroll").forEach(function (sc) {
    syncWidth(sc);
    if (window.ResizeObserver) new ResizeObserver(function () { syncWidth(sc); }).observe(sc);
  });
  // Boss view: what has scrolled under the sticky first column is clipped away (see .pg-bwrap).
  document.addEventListener("scroll", function (e) {
    const sc = e.target;
    if (sc && sc.classList && sc.classList.contains("pg-scroll")) sc.style.setProperty("--sl", sc.scrollLeft + "px");
  }, true);
  // Player page: the "Méta War" row opens the whole table of war archetypes.
  document.addEventListener("click", function (e) {
    const t = e.target.closest && e.target.closest(".wmetas-toggle");
    if (!t) return;
    const open = t.getAttribute("aria-expanded") !== "true";
    t.setAttribute("aria-expanded", String(open));
    t.parentElement.querySelector(".wmetas-body").hidden = !open;
  });
  // Player page: a row of the "Méta War" table lists every team of that archetype seen at the guilds counted (docs/data/war-archetypes.json, fetched once).
  let waData = null;
  function esc(x) { return String(x).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function openArchetype(row) {
    const wrap = row.closest(".wmetas"), prefix = wrap.dataset.prefix || "";
    waData = waData || fetch(wrap.dataset.src).then(function (r) { return r.json(); });
    waData.then(function (D) {
      const key = row.dataset.wa, lines = D.e[key] || [], isDef = key.charAt(0) === "d", label = key.slice(2);
      const team = function (units, mow) {
        return '<span class="wa-comp">' + units.map(function (u) { return unit(u, false); }).join("") + (mow ? unit(mow, true) : "") + "</span>";
      };
      const unit = function (u, mow) {
        const x = D.u[u];
        return x ? '<img class="wa-unit' + (mow ? " mow" : "") + '" src="' + prefix + x[1] + '" alt="' + esc(x[0]) + '" title="' + esc(x[0]) + '" loading="lazy">' : '<span class="wa-unit">?</span>';
      };
      const map = function (b) {
        const m = D.b[b];
        return m ? '<span class="wa-map"><img src="' + prefix + m[1] + '" alt="" loading="lazy"><span>' + esc(m[0]) + "</span></span>" : "—";
      };
      const war = function (l) { return '<a href="' + prefix + "wars/" + l[4] + '.html">S' + l[2] + " · G" + l[3] + "</a>"; };
      const TIER = { win: ["Win", "wa-w"], finish: ["Finish", "wa-f"], fail: ["Fail", "wa-x"] };
      let head, body;
      if (isDef) {
        head = "<th>Joueur</th><th>Guerre</th><th>Map</th><th>Équipe</th>";
        body = lines.map(function (l) {
          return "<tr><td>" + esc(l[0]) + " <small>" + l[1] + "</small></td><td>" + war(l) + "</td><td>" + map(l[5]) + "</td><td>" + team(l[6], l[7]) + "</td></tr>";
        }).join("");
      } else {
        head = "<th>Joueur</th><th>Guerre</th><th>Résultat</th><th>Attaque</th><th>Contre</th><th>Map</th>";
        body = lines.map(function (l) {
          const t = TIER[l[5]] || [l[5], ""];
          return "<tr><td>" + esc(l[0]) + " <small>" + l[1] + "</small></td><td>" + war(l) + '</td><td><span class="wa-tier ' + t[1] + '">' + t[0] + "</span> <small>" + l[6] + "</small></td><td>" +
            team(l[7], l[8]) + "</td><td>" + team(l[10], l[11]) + " <small>" + esc(l[9]) + "</small></td><td>" + map(l[12]) + "</td></tr>";
        }).join("");
      }
      const sub = lines.length + (isDef ? " défense" : " attaque") + (lines.length > 1 ? "s" : "") + " vue" + (lines.length > 1 ? "s" : "") + " chez " + wrap.dataset.guilds + " depuis S" + wrap.dataset.since;
      const arrow = '<svg class="arrow" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M12 5l7 7-7 7"/></svg>';
      const see = '<a class="mm-roster-btn dm-see" href="' + prefix + (isDef ? "defenses.html" : "strategie.html") + '">' + (isDef ? "Voir les défenses" : "Voir les attaques") + arrow + "</a>";  // the Défenses / Attaques page
      const dlg = document.createElement("dialog");
      dlg.className = "defense-modal atk-modal sc-modal war-seasons war-arch";
      dlg.innerHTML = '<div class="dm-head"><div class="dm-title"><div class="dm-def"><span class="dm-def-player">' + esc(label) + '</span><span class="dm-def-zone"><span class="zone-text"><b>' +
        (isDef ? "Défense" : "Attaque") + "</b><small>" + sub + '</small></span></span></div></div>' + see + '<button type="button" class="dm-close" aria-label="Fermer">×</button></div><div class="dm-body">' +
        '<table class="atk-table sc-table wa-table"><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>";
      dlg.addEventListener("click", function (ev) { if (ev.target === dlg || ev.target.closest(".dm-close")) dlg.close(); });
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
    });
  }
  document.addEventListener("click", function (e) {
    const row = e.target.closest && e.target.closest("tr[data-wa]");
    if (row && !e.target.closest("a")) openArchetype(row);
  });
  document.addEventListener("keydown", function (e) {
    const row = e.target.closest && e.target.closest("tr[data-wa]");
    if (row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openArchetype(row); }
  });
  document.addEventListener("click", function (e) {
    const bc = e.target.closest(".pg-bcell[data-bm]");
    if (bc) return openBoss(bc);
    const tog = e.target.closest(".pg-toggle button[data-view]");
    if (tog) return setView(tog);
    const head = e.target.closest(".pg-meta[data-sort], .pg-boss[data-sort]");
    if (head) return sortBy(head);
    const more = e.target.closest(".meta-more");  // player page: the chevron shows / hides the other metas
    if (more) {
      const show = more.getAttribute("aria-expanded") !== "true";
      more.closest(".rmetas").querySelectorAll(".meta-other").forEach(function (x) { x.hidden = !show; });
      more.setAttribute("aria-expanded", String(show));
      more.setAttribute("aria-label", show ? "Réduire" : "Afficher les autres métas");
      return;
    }
    const trigger = e.target.closest("[data-meta]");
    if (trigger) return open(trigger.dataset.meta);
    const dlg = e.target.closest("dialog.meta-modal");
    if (e.target.closest(".mm-close") && dlg) return dlg.close();
    if (e.target.matches("dialog.meta-modal")) e.target.close(); // backdrop = the dialog element itself
  });
  // Players list: hovering a meta's three percentages also highlights that meta's column head.
  function hover(e, on) {
    const cell = e.target.closest && e.target.closest(".pg-cell[data-meta], .pg-bcell[data-bm]");
    if (!cell) return;
    const head = document.querySelector('.pg-meta[data-sort="' + cell.dataset.col + '"], .pg-boss[data-sort="' + cell.dataset.col + '"]');
    if (head) head.classList.toggle("is-hover", on);
  }
  document.addEventListener("mouseover", function (e) { hover(e, true); });
  document.addEventListener("mouseout", function (e) { hover(e, false); });
  document.addEventListener("keydown", function (e) {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches(".mbadge[data-meta], .pg-cell[data-meta], .mtable tr[data-meta], .pg-bcell[data-bm], .pg-meta[data-sort], .pg-boss[data-sort]")) {
      e.preventDefault();
      if (e.target.matches(".pg-meta[data-sort], .pg-boss[data-sort]")) sortBy(e.target);
      else if (e.target.matches(".pg-bcell[data-bm]")) openBoss(e.target);
      else open(e.target.dataset.meta);
    }
  });
})();

// Medal tooltips: keep the bubble inside the medals row (on a phone the outer medals would push it off screen).
(function () {
  function fit(e) {
    const item = e.target.closest && e.target.closest(".medal-item");
    const tip = item && item.querySelector(".medal-tip");
    const box = item && item.closest(".medals");
    if (!tip || !box) return;
    tip.style.setProperty("--tip-dx", "0px");
    const t = tip.getBoundingClientRect(), b = box.getBoundingClientRect();
    const dx = t.left < b.left ? b.left - t.left : (t.right > b.right ? b.right - t.right : 0);
    tip.style.setProperty("--tip-dx", dx + "px");
  }
  document.addEventListener("mouseover", fit);
  document.addEventListener("focusin", fit);
})();
