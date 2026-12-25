// Switches the active metric tab on the Cycling Statistics Chart.js card (#943).
// All localized strings and Chart.js specs are rendered into `<script data-cycling-metrics>` by
// Jinja (G5); this script swaps button classes, labels, canvas visibility, and redraws Chart.js.
(function () {
  "use strict";

  function bindCard(card) {
    if (card.dataset.mcBound === "1") {
      return;
    }
    var script = card.querySelector("script[data-cycling-metrics]");
    if (!script) {
      return;
    }
    card.dataset.mcBound = "1";
    var metrics = JSON.parse(script.textContent || "{}");
    var titleEl = card.querySelector("[data-mc-title]");
    var subEl = card.querySelector("[data-mc-sub]");
    var valEl = card.querySelector("[data-mc-val]");
    var valDeskEl = card.querySelector("[data-mc-val-desktop]");
    var canvasWrap = card.querySelector("[data-mc-canvas-wrap]");
    var canvas = card.querySelector("#stats-cycling-chart");
    var emptyEl = card.querySelector("[data-mc-empty]");
    var emptyText = card.querySelector("[data-mc-empty-text]");
    var buttons = card.querySelectorAll("[data-mc-btn]");

    function selectMetric(key) {
      var entry = metrics[key];
      if (!entry) {
        return;
      }
      buttons.forEach(function (btn) {
        var active = btn.getAttribute("data-mc-btn") === key;
        btn.classList.toggle("lg-tinted", active);
        btn.classList.toggle("lg-clear", !active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
      if (titleEl) {
        titleEl.textContent = entry.title;
      }
      if (subEl) {
        subEl.textContent = entry.sub;
      }
      if (valEl) {
        valEl.textContent = entry.avg || "";
      }
      if (valDeskEl) {
        valDeskEl.textContent = entry.avg || "";
      }
      if (entry.has_data && entry.chart) {
        if (emptyEl) {
          emptyEl.classList.add("hidden");
        }
        if (canvasWrap) {
          canvasWrap.classList.remove("hidden");
        }
        if (canvas) {
          canvas.setAttribute("data-chart", JSON.stringify(entry.chart));
          canvas.setAttribute("data-label", entry.canvas_label || "");
          canvas.setAttribute("aria-label", (entry.title || "") + " chart");
          if (window.aiTrainerCharts) {
            window.aiTrainerCharts.render(canvas);
          }
        }
      } else {
        if (canvasWrap) {
          canvasWrap.classList.add("hidden");
        }
        if (emptyEl) {
          emptyEl.classList.remove("hidden");
        }
        if (emptyText) {
          emptyText.textContent = entry.empty_body || "";
        }
      }
    }

    buttons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        selectMetric(btn.getAttribute("data-mc-btn"));
      });
    });
  }

  function init() {
    document.querySelectorAll("[data-cycling-chart-card]").forEach(bindCard);
  }

  document.addEventListener("htmx:after:swap", init);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
