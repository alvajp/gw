// War-page attack tables (see build_attacks in generate_site.py): one table per
// guild, built from the compact #attacks-data JSON (rows index into its own
// unit/player/zone/map lists). The player pills pick WHICH single player's
// attacks the table shows (the first pill is preselected). Names + portraits come from the page's shared #defense-data blob.
(function () {
  const OUTCOME = { w: ["Victoire", "is-win"], f: ["Finish", "is-finish"], x: ["Échec", "is-fail"], u: ["?", ""] };

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function init() {
    const dataEl = document.getElementById("attacks-data");
    const shared = document.getElementById("defense-data");
    if (!dataEl || !shared || dataEl.dataset.ready) return;
    dataEl.dataset.ready = "1";
    const d = JSON.parse(dataEl.textContent);
    const info = JSON.parse(shared.textContent); // {units: {id: [name, src]}, players: {uid: name}}

    function portrait(i, mow) {
      if (i < 0) return "";
      const id = d.u[i];
      const u = info.units[id];
      const cls = "unit" + (mow ? " mow" : "");
      if (!u) return '<span class="' + cls + ' unit-missing" title="' + esc(id) + '">?</span>';
      return '<img class="' + cls + '" src="' + u[1] + '" alt="' + esc(u[0]) + '" title="' + esc(u[0]) + '" loading="lazy">';
    }
    function comp(units, mow) {
      return units.map(function (i) { return portrait(i, false); }).join("") + portrait(mow, true);
    }

    document.querySelectorAll(".attacks-block").forEach(function (block) {
      const rows = d.t[parseInt(block.dataset.team, 10)] || [];
      const tbody = block.querySelector("tbody");
      const scroller = block.querySelector(".attacks-scroll");

      // Our section of the Attaques page: the filter lines ("" = all), combined.
      const filters = { res: "", map: "", arch: "", rep: false };
      let current = null;
      function keep(r) {
        return (filters.res === "" || r[1] === filters.res) && (filters.map === "" || String(r[8]) === filters.map) &&
          (filters.arch === "" || String(r[12]) === filters.arch) && (!filters.rep || !!r[11]);
      }

      function rowHtml(r) {
          const o = OUTCOME[r[1]] || OUTCOME.u;
          const map = r[8] >= 0 ? d.m[r[8]] : null;
          const mapHtml = (map ? '<img class="map-thumb" src="' + map[1] + '" alt="" loading="lazy">' : "") +
            '<span class="zone-text"><b>' + esc(d.z[r[7]]) + (window.zoneTier ? window.zoneTier(d.z[r[7]]) : "") + '</b>' + (map ? "<small>" + esc(map[0]) + "</small>" : "") + "</span>";
          // Clickable when the map is known: placement.js shows both lineups on the map's hexes.
          const pl = map ? ' tabindex="0" data-pl-img="' + esc(map[1]) + '" data-pl-att="' + r[3].map(function (i) { return d.u[i]; }).join(" ") +
            '" data-pl-def="' + r[5].map(function (i) { return d.u[i]; }).join(" ") + '" data-pl-am="' + (r[4] >= 0 ? d.u[r[4]] : "") + '" data-pl-dm="' + (r[6] >= 0 ? d.u[r[6]] : "") + '"' : "";
          return "<tr" + pl + ' data-rar="' + (r[10] || "") + '">' +
            '<td class="a-comp">' + comp(r[3], r[4]) + "</td>" +
            '<td class="a-def">' + comp(r[5], r[6]) + "</td>" +
            '<td class="a-score ' + o[1] + '" title="' + o[0] + '">' + (r[11] ? '<a class="atk-playlink" href="' + d.r + "r/" + r[11] + '.html" title="Voir le replay"><span class="atk-playmark" aria-label="Replay disponible">▶</span></a>' : "") + r[2] + "</td>" +
            '<td class="a-map">' + mapHtml + "</td></tr>";
      }

      // One player's attacks, or everybody's ("all"). Everybody's are thousands: they are built by batches, the next one when the list is scrolled near its end.
      const BATCH = 100;
      let pending = [];
      function more() {
        const part = pending.slice(0, BATCH);
        pending = pending.slice(BATCH);
        tbody.insertAdjacentHTML("beforeend", part.map(rowHtml).join(""));
      }
      function show(p) {
        current = p;
        pending = rows.filter(function (r) { return (p === "all" || String(r[0]) === p) && keep(r); });
        tbody.innerHTML = pending.length ? "" : '<tr><td colspan="4">Aucune attaque avec ces filtres</td></tr>';
        if (scroller) scroller.scrollTop = 0;
        if (pending.length) more();
      }
      if (scroller) scroller.addEventListener("scroll", function () {
        if (pending.length && scroller.scrollTop + scroller.clientHeight > scroller.scrollHeight - 600) more();
      }, { passive: true });

      // A filter changed: only the players who have such an attack keep their pill; the one shown stays if it can, else the first one.
      function applyFilters() {
        const who = {};
        rows.forEach(function (r) { if (keep(r)) who[r[0]] = true; });
        const chips = Array.prototype.slice.call(block.querySelectorAll(".attacks-chips .chip"));
        chips.forEach(function (c) { c.hidden = c.dataset.p !== "all" && !who[c.dataset.p]; });
        const act = chips.filter(function (c) { return !c.hidden && c.dataset.p === current; })[0] || chips.filter(function (c) { return !c.hidden; })[0];
        chips.forEach(function (c) { c.classList.toggle("active", c === act); });
        if (act) show(act.dataset.p);
      }
      block.addEventListener("click", function (e) {
        const btn = e.target.closest("button[data-f]");
        if (!btn) return;
        const f = btn.dataset.f;
        if (f === "rep") {
          filters.rep = !filters.rep;
          btn.setAttribute("aria-pressed", String(filters.rep));
        } else {
          filters[f] = btn.dataset.v;
          block.querySelectorAll('button[data-f="' + f + '"]').forEach(function (c) { c.setAttribute("aria-pressed", String(c === btn)); });
        }
        applyFilters();
      });

      const first = block.querySelector(".attacks-chips .chip.active") || block.querySelector(".attacks-chips .chip");
      if (first) show(first.dataset.p);

      block.querySelector(".attacks-chips").addEventListener("click", function (e) {
        const chip = e.target.closest(".chip[data-p]");
        if (!chip || chip.classList.contains("active")) return;
        block.querySelectorAll(".attacks-chips .chip.active").forEach(function (c) { c.classList.remove("active"); });
        chip.classList.add("active");
        show(chip.dataset.p);
      });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
