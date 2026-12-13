// Chip toggle shared by every chart-wrap on the page ("Moyenne"/"Efficience"/
// etc on the points histogram, "Scores" alone for now on the box-plot chart
// below it) -- matched by class (.chart-wrap), not a single id, since a page
// can have more than one of these wraps at once, each with its own
// independent chip/metric state.
// Every metric is pre-rendered as a static SVG; this just shows/hides them.
// On index.html each metric also has an "active players only" variant
// (data-active-filter="active", see render_average_chart
// in generate_site.py) alongside the full one (data-active-filter="all") for
// the header's roster toggle (active-toggle.js) to switch between -- so
// showing the right chart-scroll means matching BOTH the selected metric
// AND the current filter state, not just the metric alone.
// Delegated on document so it keeps working after page-transition.js swaps
// a chart-wrap's contents on client-side navigation (no re-init needed).
(function () {
  function showMatchingScroll(wrap) {
    const activeChip = wrap.querySelector(".chip.active[data-metric]");
    const metric = activeChip ? activeChip.dataset.metric : null;
    const filter = wrap.dataset.activeFilter || "all";
    const ms = wrap.dataset.ms || "";  // "Fiabilité" sub-filter: all tokens, or those with 2 / 1 / 0 Medicae buffs
    const res = wrap.dataset.res || "";  // ... and what counts: a win or a finish (""), or a win only ("w")
    wrap.querySelectorAll(".chart-sub").forEach(function (sub) { sub.hidden = metric !== "victoire"; });
    wrap.querySelectorAll(".chart-scroll[data-metric]").forEach(function (el) {
      const matchesMetric = el.dataset.metric === metric;
      const matchesFilter = !el.dataset.activeFilter || el.dataset.activeFilter === filter;
      const matchesMs = !("ms" in el.dataset) || el.dataset.ms === ms;
      const matchesRes = !("res" in el.dataset) || el.dataset.res === res;
      el.style.display = matchesMetric && matchesFilter && matchesMs && matchesRes ? "" : "none";
    });
  }
  window.showMatchingScroll = showMatchingScroll;

  function setLegend(wrap) {
    const legend = wrap.querySelector(".chart-legend");
    const chip = wrap.querySelector(".chip.active[data-metric]");
    if (!legend || !chip) return;
    // "Fiabilité" has one chart per sub-filter choice, each with its own legend: the one in view says it
    const shown = Array.prototype.filter.call(wrap.querySelectorAll(".chart-scroll[data-legend]"), function (el) { return el.style.display !== "none"; })[0];
    legend.textContent = (shown || chip).dataset.legend || "";
  }

  document.addEventListener("click", function (e) {
    const sub = e.target.closest(".ms-sub, .res-sub");
    if (sub) {
      const box = sub.closest(".chart-wrap"), key = sub.classList.contains("ms-sub") ? "ms" : "res";
      box.dataset[key] = sub.dataset[key];
      box.querySelectorAll("." + key + "-sub").forEach(function (b) { b.setAttribute("aria-pressed", String(b === sub)); });
      showMatchingScroll(box);
      setLegend(box);
      return;
    }
    const chip = e.target.closest(".chip[data-metric]");
    if (!chip) return;
    const wrap = chip.closest(".chart-wrap");
    if (!wrap) return;
    wrap.querySelectorAll(".chip").forEach(function (c) {
      c.classList.toggle("active", c === chip);
    });
    showMatchingScroll(wrap);
    setLegend(wrap);
  });
})();
