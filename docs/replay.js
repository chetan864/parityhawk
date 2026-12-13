// Replays the real output of `parityhawk demo`. Text only, no HTML injection.
(function () {
  var LINES = [
"$ pip install parityhawk",
"$ parityhawk demo",
"Building demo tables in parityhawk-demo (2,000 rows) ...",
"Running:  parityhawk compare parityhawk-demo/pair.yml",
"",
"ParityHawk 0.1.0  ·  sales_fact demo",
"  old  sqlite: sales_fact",
"  new  duckdb: fct_sales",
"",
"Rows: 2,000 vs 2,000  ✅",
"Totals that differ:",
"  • order_id sum: 2001000 vs 2002012",
"  • order_id max: 2000 vs 2002",
"  • amount sum: 106770.0 vs 106698.77",
"  • amount max: 104.97 vs 117.49",
"  • note non-NULL values: 200 vs 208",
"Rows with differences: 115",
"  • 44 rows  amount: Rounding  [explained]",
"      e.g. key 45: old 21.65  →  new 21.66",
"      why: The old and new systems round at different steps (for example per line vs on the total).",
"  • 40 rows  region: CHAR padding  [explained]",
"      e.g. key 50: old 'N*··'  →  new 'N*'",
"      why: The old column is CHAR(n), which pads with spaces; the new one is VARCHAR.",
"  • 10 rows  cust_name: Upper/lower case  [explained]",
"      e.g. key 3: old 'c*******·*'  →  new 'C*******·*'",
"      why: One side changes case (common in legacy ETL).",
"  • 8 rows  note: NULL vs empty text  [explained]",
"      e.g. key 7: old NULL  →  new ''",
"      why: Oracle stores '' as NULL; most new platforms keep it as ''.",
"  • 7 rows  order_ts: Time-zone shift (new is +5:30 vs old)  [explained]",
"      e.g. key 11: old '2026-12-01·00:11:00'  →  new 2026-12-01 05:41:00",
"      why: One side stores local time, the other UTC.",
"  • 5 rows  product_code: Number written differently  [explained]",
"      e.g. key 9: old '0***'  →  new 109",
"      why: Leading zeros or decimal places were lost when a column changed type.",
"  • 2 rows  Row missing in new  [INVESTIGATE]",
"      e.g. key 997: old present  →  new missing",
"      why: A filter or join in the new pipeline drops these rows.",
"  • 2 rows  Extra row in new  [INVESTIGATE]",
"      e.g. key 2001: old missing  →  new present",
"      why: The new pipeline adds rows (filter or join differs).",
"  • 1 row  amount: Different value  [INVESTIGATE]",
"      e.g. key 777: old 92.49  →  new 117.49",
"      why: A logic difference. Investigate this one.",
"Note: Column order_ts changed kind: text in old, ts in new.",
"Note: Column product_code changed kind: text in old, int in new.",
"Note: Text values are masked in this report. Use --no-mask to show them.",
"",
"Verdict: ❌ MISMATCH  Some differences have no known cause. Investigate before sign-off.",
"(0.05s, method: direct)",
"",
"Report: parityhawk-demo/parityhawk-report/report.html",
"JSON:   parityhawk-demo/parityhawk-report/result.json",
"",
"Try next: open the report, then edit pair.yml in that folder (uncomment accept:) and run the compare again."
];
  var term = document.getElementById("term");
  if (!term) return;
  function cls(l) {
    if (l.indexOf("$ ") === 0) return "c";
    if (l.indexOf("INVESTIGATE") > -1 || l.indexOf("MISMATCH") > -1) return "r";
    if (l.indexOf("[explained]") > -1) return "w";
    if (l.indexOf("      ") === 0 || l.indexOf("Note:") === 0) return "g";
    return "";
  }
  function add(l) {
    var s = document.createElement("span");
    var c = cls(l);
    if (c) s.className = c;
    s.textContent = l + "\n";
    term.appendChild(s);
  }
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce || !("IntersectionObserver" in window)) { LINES.forEach(add); return; }
  var started = false;
  new IntersectionObserver(function (es, ob) {
    if (started || !es[0].isIntersecting) return;
    started = true; ob.disconnect();
    var i = 0;
    (function next() {
      if (i >= LINES.length) return;
      add(LINES[i]);
      var wait = LINES[i].indexOf("$ ") === 0 ? 700 : (i < 4 ? 400 : 60);
      i++;
      setTimeout(next, wait);
    })();
  }, { threshold: 0.3 }).observe(term);
})();
