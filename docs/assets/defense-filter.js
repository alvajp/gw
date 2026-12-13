// War-page "Défense" (see render_defense_section in generate_site.py): each
// guild's table shows its first 5 rows; the centered chevron button under it
// expands/collapses the rest. Visibility is by row POSITION, re-applied after a
// column sort (sort-table.js reorders the rows), so the 5 visible ones are
// always the top 5 of the current order. Delegated on document, like the other
// chip scripts, so it needs no re-init after client-side navigation.
(function () {
  const LIMIT = 5;

  function apply(block) {
    const open = block.dataset.expanded === "1";
    const max = parseInt(block.dataset.max, 10) || Infinity;  // Défenses page: more rows than are ever listed, for the filters to pick among
    let k = 0;
    block.querySelectorAll("tbody tr").forEach(function (tr) {
      if (tr.dataset.out) { tr.hidden = true; return; }  // no attack of the filter's archetype against it
      tr.hidden = k >= max || (!open && k >= LIMIT);
      k++;
    });
    const btn = block.querySelector(".defense-more");
    if (btn) {
      if (block.dataset.max) {
        const extra = Math.min(k, max) - LIMIT;
        btn.hidden = extra <= 0;
        btn.dataset.extra = Math.max(0, extra);
      }
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.setAttribute("aria-label", open ? "Réduire" : "Afficher les " + btn.dataset.extra + " autres");
    }
  }

  document.addEventListener("click", function (e) {
    const btn = e.target.closest(".defense-more");
    if (btn) {
      const block = btn.closest(".defense-block");
      if (!block) return;
      block.dataset.expanded = block.dataset.expanded === "1" ? "0" : "1";
      apply(block);
      return;
    }
    const th = e.target.closest(".defense-table th");
    if (th) {
      const block = th.closest(".defense-block");
      // sort-table.js's own click handler on the <th> runs first (it is bound
      // on the element, before this document-level one bubbles up).
      if (block) apply(block);
    }
  });

  // ---- Défenses page: the filter lines of a guild (map, then archetype of the attack) ----
  const BUFFS = ["MS", "AP", "AA", "AR", "FP", "LP"];

  // The figures of a row (tokens, mean score, fail rate, buffs) for the attacks of one archetype; "" = all of them, the figures the page was written with.
  function figures(tr, arch) {
    if (!tr._all) {
      tr._all = JSON.parse(tr.dataset.attacks || "[]");
      tr._cells = [3, 4, 5, 6].map(function (i) { return tr.children[i].innerHTML; });
    }
    const list = arch === "" ? tr._all : tr._all.filter(function (a) { return String(a[5]) === arch; });
    let score = 0, fails = 0;
    const buffs = {};
    list.forEach(function (a) {
      score += a[2];
      fails += a[6];
      BUFFS.forEach(function (b) { buffs[b] = (buffs[b] || 0) + ((a[7] || {})[b] || 0); });
    });
    const n = list.length;
    let cells = tr._cells;
    if (arch !== "" && n) {
      const items = BUFFS.filter(function (b) { return buffs[b] / n > 0.05; }).map(function (b) {
        return "<li>" + b + "&nbsp;×" + (buffs[b] / n).toFixed(1).replace(/\.0$/, "") + "</li>";
      }).join("");
      cells = [String(n), String(Math.round(score / n)), Math.round(100 * fails / n) + "&nbsp;%", items ? '<ul class="buff-list">' + items + "</ul>" : '<span class="buff-none">aucun</span>'];
    }
    [3, 4, 5, 6].forEach(function (i, k) { tr.children[i].innerHTML = cells[k]; });
    return { tr: tr, n: n, avg: n ? score / n : 0 };
  }

  function filterDefenses(section) {
    const value = function (f) { const c = section.querySelector('button[data-df="' + f + '"][aria-pressed="true"]'); return c ? c.dataset.v : ""; };
    const map = value("map"), arch = value("arch");
    let listed = 0, first = null, opened = false;
    section.querySelectorAll(".map-defense").forEach(function (block) {
      const tbody = block.querySelector("tbody");
      if (!block._rows) block._rows = Array.prototype.slice.call(tbody.rows);  // the order of the page: lowest mean score first
      const rows = block._rows.map(function (tr, i) { const r = figures(tr, arch); r.i = i; return r; });
      rows.sort(arch === "" ? function (a, b) { return a.i - b.i; } : function (a, b) { return !a.n - !b.n || a.avg - b.avg || b.n - a.n || a.i - b.i; });  // the rows left out go last
      let n = 0;
      rows.forEach(function (r) {
        if (r.n) { delete r.tr.dataset.out; n++; } else r.tr.dataset.out = "1";
        r.tr.dataset.arch = arch;
        tbody.appendChild(r.tr);
      });
      block.hidden = !n || (map !== "" && block.dataset.board !== map);
      block.querySelector(".map-count").textContent = n + " défense" + (n > 1 ? "s" : "");
      apply(block);
      if (!block.hidden) {
        listed++;
        first = first || block;
        opened = opened || block.open;
        if (map !== "") block.open = true;
      }
    });
    if (first && !opened) first.open = true;
    section.querySelector(".def-empty").hidden = listed > 0;
  }

  document.addEventListener("click", function (e) {
    const chip = e.target.closest("button[data-df]");
    if (!chip) return;
    const section = chip.closest(".opp-section");
    section.querySelectorAll('button[data-df="' + chip.dataset.df + '"]').forEach(function (c) { c.setAttribute("aria-pressed", String(c === chip)); });
    filterDefenses(section);
  });

  // ---- Click a defense row: modal with every attack thrown at that defense ----
  const OUTCOME = { w: ["Victoire", "is-win"], f: ["Finish", "is-finish"], x: ["Échec", "is-fail"], u: ["?", ""] };
  let data = null;

  function getData() {
    // Not cached when the blob is absent: index<->season client-side nav swaps
    // it in and out of the page.
    const el = document.getElementById("defense-data");
    if (!el) return { units: {}, players: {} };
    if (!data || data.src !== el.textContent) {
      data = JSON.parse(el.textContent);
      data.src = el.textContent;
    }
    return data;
  }

  function portrait(id, mow) {
    const u = getData().units[id];
    if (!u) return '<span class="unit unit-missing' + (mow ? " mow" : "") + '" title="' + id + '">?</span>';
    return '<img class="unit' + (mow ? " mow" : "") + '" src="' + u[1] + '" alt="' + u[0] + '" title="' + u[0] + '">';
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  // Attributes that make an attack row open the placement modal (placement.js).
  function plAttrs(img, att, def, am, dm) {  // am / dm: the machine of war of the attack / of the defense (unit ids)
    return img ? ' tabindex="0" data-pl-img="' + esc(img) + '" data-pl-att="' + att.join(" ") + '" data-pl-def="' + def.join(" ") + '" data-pl-am="' + (am || "") + '" data-pl-dm="' + (dm || "") + '"' : "";
  }

  // The dialog keeps the height it opened with: filtering its attacks by line must not shrink it (the centred dialog would jump and drag the page behind with it).
  function holdHeight(modal) {
    modal.style.minHeight = "";
    modal.style.minHeight = modal.offsetHeight + "px";
  }

  function openModal(tr) {
    const modal = document.getElementById("defense-modal");
    if (!modal) return;
    const attacks = JSON.parse(tr.dataset.attacks || "[]").filter(function (a) { return !tr.dataset.arch || String(a[5]) === tr.dataset.arch; });  // Défenses page: the filter's attacks only
    const names = getData().players;
    // Header: the defense itself, cloned from the row's own cells.
    const cells = tr.children;
    const mapImg = cells[1].querySelector(".map-thumb");
    const defIds = Array.prototype.map.call(cells[2].querySelectorAll(".unit:not(.mow)"), function (img) {
      return (img.getAttribute("src").match(/([^\/]+)\.webp/) || [])[1];
    });
    const defMowImg = cells[2].querySelector(".unit.mow"), defMow = defMowImg ? (defMowImg.getAttribute("src").match(/([^\/]+)\.webp/) || [])[1] : "";
    // Same header as the defender dialog: player, the map tile (thumbnail, zone, map name), the team. The "by map" lists have no map in their rows: it comes from the row's data-*.
    const zoneHtml = tr.dataset.map
      ? '<img class="map-thumb" src="' + esc(tr.dataset.map) + '" alt="" loading="lazy"><span class="zone-text"><b>' + esc(tr.dataset.zone) + (window.zoneTier ? window.zoneTier(tr.dataset.zone) : "") + "</b><small>" +
        esc(tr.dataset.mapName) + " · " + esc(tr.dataset.war) + "</small></span>"
      : cells[1].innerHTML;
    modal.querySelector(".dm-title").innerHTML =
      '<div class="dm-def"><span class="dm-def-player">' + cells[0].innerHTML + '</span>' +
      '<span class="dm-def-zone">' + zoneHtml + '</span>' +
      '<span class="dm-def-comp">' + cells[2].innerHTML + '</span></div>';

    modal.querySelector(".dm-body").innerHTML = attacks.map(function (a) {
      const o = OUTCOME[a[1]] || OUTCOME.u;
      const comp = a[3].map(function (u) { return portrait(u, false); }).join("") + (a[4] ? portrait(a[4], true) : "");
      return '<div class="dm-row"' + plAttrs(tr.dataset.map || (mapImg && mapImg.getAttribute("src")), a[3], defIds, a[4], defMow) + '>' +
        '<span class="dm-player">' + esc(names[a[0]] || a[0]) + '</span>' +
        '<span class="dm-comp" data-rar="' + esc(tr.dataset.rar || "") + '">' + comp + '</span>' +
        '<span class="dm-result ' + o[1] + '">' + o[0] + '</span>' +
        '<span class="dm-score">' + a[2] + '</span></div>';
    }).join("");
    if (modal.showModal) modal.showModal(); else modal.setAttribute("open", "");
    holdHeight(modal);
  }

  // ---- Click a defender under a map tile: its lineups on top, every attack below ----
  function openDefenderModal(chip) {
    const modal = document.getElementById("defense-modal");
    if (!modal) return;
    const d = JSON.parse(chip.dataset.def);
    const names = getData().players;
    modal.querySelector(".dm-title").innerHTML =
      '<div class="dm-def"><span class="dm-def-player">' + esc(names[d.p] || d.p) + '</span>' +
      '<span class="dm-def-zone">' + (d.i ? '<img class="map-thumb" src="' + d.i + '" alt="">' : "") +
      '<span class="zone-text"><b>' + esc(d.z) + (window.zoneTier ? window.zoneTier(d.z) : "") + '</b><small>' + esc(d.m) + '</small></span></span></div>';

    const lines = d.l.map(function (l, i) {
      const comp = l[0].map(function (u) { return portrait(u, false); }).join("") + (l[1] ? portrait(l[1], true) : "");
      return '<div class="dm-lineup" role="button" tabindex="0" data-line="' + (i + 1) + '">' +
        '<span class="dm-linestats">' + l[2] + " att. · " + l[3] + " échec" + (l[3] > 1 ? "s" : "") + " · " + l[4] + '</span>' +
        '<span class="dm-comp" data-rar="' + esc(l[5] || "") + '">' + comp + '</span></div>';
    }).join("");

    const attacks = d.a.map(function (a) {
      const o = OUTCOME[a[1]] || OUTCOME.u;
      const comp = a[3].map(function (u) { return portrait(u, false); }).join("") + (a[4] ? portrait(a[4], true) : "");
      const line = d.l[a[5] - 1];
      return '<div class="dm-row' + (d.h && a[0] === d.h ? " dm-hl" : "") + '" data-line="' + a[5] + '"' + plAttrs(d.i, a[3], line ? line[0] : [], a[4], line ? line[1] : "") + '>' +
        '<span class="dm-player">' + esc(names[a[0]] || a[0]) + '</span>' +
        '<span class="dm-comp" data-rar="' + esc(line && line[5] || "") + '">' + comp + '</span>' +
        '<span class="dm-result ' + o[1] + '">' + o[0] + '</span>' +
        '<span class="dm-score">' + a[2] + '</span></div>';
    }).join("");

    modal.querySelector(".dm-body").innerHTML =
      '<section class="dm-block"><div class="dm-th dm-th-lines"><span>Défense</span><span>Compo</span></div>' + lines + '</section>' +
      '<section class="dm-block"><div class="dm-th dm-th-attacks"><span>Attaques <span class="dm-count">' + d.a.length + '</span></span><span>Compo</span><span>Résultat</span><span>Score</span></div>' + attacks + '</section>';
    const first = modal.querySelector(".dm-lineup");
    if (first) selectLine(first);  // the first defense line is selected on opening; its attacks are the ones listed
    if (modal.showModal) modal.showModal(); else modal.setAttribute("open", "");
    holdHeight(modal);
  }

  // A defense line of the defender dialog is the filter of the attacks below: exactly one is selected, the attacks against it are listed.
  function selectLine(lineEl) {
    const body = lineEl.closest(".dm-body");
    const line = lineEl.dataset.line;
    body.querySelectorAll(".dm-lineup").forEach(function (l) { l.classList.toggle("active", l === lineEl); l.setAttribute("aria-pressed", l === lineEl ? "true" : "false"); });
    let shown = 0;
    body.querySelectorAll(".dm-row[data-line]").forEach(function (row) {
      row.hidden = row.dataset.line !== line;
      if (!row.hidden) shown++;
    });
    const count = body.querySelector(".dm-count");
    if (count) count.textContent = shown;
  }

  document.addEventListener("click", function (e) {
    const lineEl = e.target.closest(".dm-lineup[data-line]");
    if (lineEl) {
      selectLine(lineEl);
      return;
    }
    const defChip = e.target.closest(".map-def");
    if (defChip) {
      openDefenderModal(defChip);
      return;
    }
    if (e.target.closest(".dm-close")) {
      const m = document.getElementById("defense-modal");
      if (m) m.close();
      return;
    }
    const modal = e.target.closest(".defense-modal");
    if (e.target.classList && e.target.classList.contains("defense-modal")) {
      e.target.close(); // click on the backdrop
      return;
    }
    if (modal) return;
    const tr = e.target.closest(".defense-table tbody tr[data-attacks]");
    if (tr && !e.target.closest("a, button")) openModal(tr);
  });

  document.addEventListener("keydown", function (e) {
    const lineEl = (e.key === "Enter" || e.key === " ") && e.target.closest && e.target.closest(".dm-lineup[data-line]");
    if (lineEl) {
      e.preventDefault();
      selectLine(lineEl);
      return;
    }
    if (e.key !== "Enter") return;
    const tr = e.target.closest && e.target.closest(".defense-table tbody tr[data-attacks]");
    if (tr) openModal(tr);
  });
})();
