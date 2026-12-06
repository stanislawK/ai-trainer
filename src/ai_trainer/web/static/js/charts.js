// Builds the progress line chart on the History progress page (ADR-0019, ticket #517).
// Vendored Chart.js: static/vendor/chart-4.5.1.umd.min.js, v4.5.1 from the npm package
// `chart.js` (dist/chart.umd.js), sha256
// ecc3cd1eeb8c34d2178e3f59fd63ec5a3d84358c11730af0b9958dc886d7652a.
// "All machines" (#682) sends `datasets` ([{label, values}]) instead of `values`: one line per
// dataset in primary, secondary and accent, a legend, and `null` where a line has no day; a null
// label is named by `data-none-label`. Nothing is converted between machines (ADR-0037).
// Each <canvas data-chart="{labels, values, unit, order}"> gets one line: `values` is a number
// per day, oldest first, or null for a band with no place in the athlete's order, which is
// marked by a dashed vertical line and not plotted (B39). A band chart's `order` names its y
// axis, lightest first. A speed chart (#626) carries its words on the canvas, from the template:
// `data-unit-note` ("faster ↑") follows the unit on the y axis, and `data-marker` ("no
// distance") labels each dashed line. Colours come from the daisyUI variables (primary for the line,
// base-content for grid and text) and the chart redraws when the theme changes.
(function () {
  "use strict";

  var charts = new Map();

  function cssColor(name) {
    var probe = document.createElement("span");
    probe.style.color = "var(" + name + ")";
    document.body.appendChild(probe);
    var color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  }

  function palette() {
    var text = cssColor("--color-base-content");
    return {
      primary: cssColor("--color-primary"),
      lines: [
        cssColor("--color-primary"),
        cssColor("--color-secondary"),
        cssColor("--color-accent"),
      ],
      text: text,
      grid: "color-mix(in srgb, " + text + " 12%, transparent)",
    };
  }

  // A dashed vertical line at every day with no value.
  var markUnplaced = {
    id: "markUnplaced",
    afterDatasetsDraw: function (chart) {
      var sets = chart.config.data.datasets;
      // One line: a null is unplaced. Several lines: a null is also "no entry that day", so
      // only a day a line flags as unplaced is marked (#682).
      var marked = sets[0].data.map(function (value, index) {
        return sets.length > 1
          ? sets.some(function (set) {
              return set.unplaced && set.unplaced[index];
            })
          : value === null;
      });
      var area = chart.chartArea;
      var ctx = chart.ctx;
      ctx.save();
      ctx.setLineDash([3, 4]);
      ctx.strokeStyle = chart.options.color;
      ctx.globalAlpha = 0.4;
      ctx.lineWidth = 1;
      marked.forEach(function (isMarked, index) {
        if (!isMarked) {
          return;
        }
        var x = chart.scales.x.getPixelForValue(index);
        ctx.beginPath();
        ctx.moveTo(x, area.top);
        ctx.lineTo(x, area.bottom);
        ctx.stroke();
        if (chart.$marker) {
          ctx.save();
          ctx.setLineDash([]);
          ctx.globalAlpha = 0.7;
          ctx.fillStyle = chart.options.color;
          ctx.font = "11px system-ui, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(chart.$marker, x, area.top + 10);
          ctx.restore();
        }
      });
      ctx.restore();
    },
  };

  function options(spec, colors) {
    var band = spec.order.length > 0;
    var y = {
      grid: { color: colors.grid },
      ticks: { color: colors.text },
      title: {
        display: !band && !!spec.unit,
        text: spec.note ? spec.unit + " · " + spec.note : spec.unit,
        color: colors.text,
      },
    };
    if (band) {
      y.min = 0;
      y.max = spec.order.length + 1;
      y.ticks.stepSize = 1;
      y.ticks.callback = function (value) {
        return Number.isInteger(value) ? spec.order[value - 1] || "" : "";
      };
    } else {
      y.beginAtZero = false;
      if (spec.note) {
        // Speed (#626): one decimal, as Gym Measures v2 draws it ("15.0").
        y.ticks.callback = function (value) {
          return Number(value).toFixed(1);
        };
      }
    }
    return {
      responsive: true,
      maintainAspectRatio: false,
      color: colors.text,
      plugins: {
        legend: { display: !!spec.datasets, labels: { color: colors.text } },
        tooltip: { enabled: true },
      },
      scales: { x: { grid: { color: colors.grid }, ticks: { color: colors.text } }, y: y },
    };
  }

  function lineOf(data, label, color, unplaced) {
    return {
      label: label,
      data: data,
      unplaced: unplaced,
      borderColor: color,
      backgroundColor: color,
      borderWidth: 2.25,
      pointRadius: 3.5,
      tension: 0,
      spanGaps: true,
    };
  }

  function datasetsOf(spec, colors, noneLabel) {
    if (!spec.datasets) {
      return [lineOf(spec.values, "", colors.primary, null)];
    }
    return spec.datasets.map(function (set, index) {
      var color = colors.lines[index % colors.lines.length];
      return lineOf(set.values, set.label === null ? noneLabel : set.label, color, set.unplaced);
    });
  }

  function draw(canvas) {
    var spec = JSON.parse(canvas.getAttribute("data-chart"));
    spec.note = canvas.getAttribute("data-unit-note") || "";
    var colors = palette();
    var noneLabel = canvas.getAttribute("data-none-label") || "";
    var chart = new window.Chart(canvas, {
      type: "line",
      data: { labels: spec.labels, datasets: datasetsOf(spec, colors, noneLabel) },
      options: options(spec, colors),
      plugins: [markUnplaced],
    });
    chart.$marker = canvas.getAttribute("data-marker") || "";
    charts.set(canvas, { chart: chart, spec: spec });
  }

  function redraw() {
    charts.forEach(function (entry) {
      var colors = palette();
      entry.chart.config.data.datasets.forEach(function (dataset, index) {
        var color = colors.lines[index % colors.lines.length];
        dataset.borderColor = color;
        dataset.backgroundColor = color;
      });
      entry.chart.options = options(entry.spec, colors);
      entry.chart.update("none");
    });
  }

  function init() {
    if (!window.Chart) {
      return;
    }
    document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
      if (!charts.has(canvas)) {
        draw(canvas);
      }
    });
  }

  new MutationObserver(redraw).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme"],
  });
  init();
})();
