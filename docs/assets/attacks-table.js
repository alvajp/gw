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

    // Strategy page: the guild chips above the maps choose which opponents' attacks count (see opp-filter.js).
    function chosenGuilds(block) {
      if (block && block.dataset.guild) return [block.dataset.guild];  // one section per opponent guild
      return Array.prototype.map.call(document.querySelectorAll("#opp-map-wrap .opp-filter .chip.active"), function (c) { return c.dataset.g; });
    }

    document.querySelectorAll(".attacks-block").forEach(function (block) {
      const rows = d.t[parseInt(block.dataset.team, 10)] || [];
      const tbody = block.querySelector("tbody");
      const byGuild = block.dataset.filter === "g";

      // Our section of the Attaques page: the filter lines ("" = all), combined.
      const filters = { ms: "", g: "", map: "", rep: false };
      let current = null;
      function keep(r) {
        const guild = d.g ? d.g[r[9]] || "" : "";
        return (filters.ms === "" || String(r[12]) === filters.ms) &&
          (filters.g === "" || (filters.g === "Alpha Legion" ? guild.indexOf(filters.g) >= 0 : guild === filters.g)) &&
          (filters.map === "" || String(r[8]) === filters.map) && (!filters.rep || !!r[11]);
      }

      // Exactly one player is shown at a time; rows are built only for that player.
      function show(p) {
        current = p;
        const chosen = byGuild ? chosenGuilds(block) : null;
        tbody.innerHTML = rows.filter(function (r) {
          return String(r[0]) === p && (!byGuild || chosen.indexOf(d.g[r[9]]) >= 0) && keep(r);
        }).map(function (r) {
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
        }).join("");
      }

      // A filter changed: only the players who have such an attack keep their pill; the one shown stays if it can, else the first one.
      function applyFilters() {
        const who = {};
        rows.forEach(function (r) { if (keep(r)) who[r[0]] = true; });
        const chips = Array.prototype.slice.call(block.querySelectorAll(".attacks-chips .chip"));
        chips.forEach(function (c) { c.hidden = !who[c.dataset.p]; });
        const act = chips.filter(function (c) { return !c.hidden && c.dataset.p === current; })[0] || chips.filter(function (c) { return !c.hidden; })[0];
        chips.forEach(function (c) { c.classList.toggle("active", c === act); });
        if (act) show(act.dataset.p);
        else tbody.innerHTML = '<tr><td colspan="4">Aucune attaque avec ces filtres</td></tr>';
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

      // With guild chips: only the players who met a chosen guild get a pill; the first visible one is selected.
      function refresh() {
        const chosen = chosenGuilds(block);
        const chips = block.querySelectorAll(".attacks-chips .chip");
        chips.forEach(function (c) {
          c.hidden = !(c.dataset.gs || "").split("|").some(function (g) { return chosen.indexOf(g) >= 0; });
        });
        let act = block.querySelector(".attacks-chips .chip.active:not([hidden])");
        if (!act) {
          chips.forEach(function (c) { c.classList.remove("active"); });
          act = block.querySelector(".attacks-chips .chip:not([hidden])");
          if (act) act.classList.add("active");
        }
        if (act) show(act.dataset.p); else tbody.innerHTML = "";
      }
      if (byGuild) {
        refresh();
        document.addEventListener("opp-change", refresh);
      } else {
        const first = block.querySelector(".attacks-chips .chip.active") || block.querySelector(".attacks-chips .chip");
        if (first) show(first.dataset.p);
      }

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
