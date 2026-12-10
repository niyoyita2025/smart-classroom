(function () {
  function init() {
    if (!window.Chart) return;
    document.querySelectorAll('canvas[data-dp-src]').forEach(function (el) {
      var node = document.getElementById(el.dataset.dpSrc);
      if (!node) return;
      var d = JSON.parse(node.textContent);
      if (!d.labels || !d.labels.length) return;
      var grid = 'rgba(148,163,184,.12)';
      var scales = {
        x: { ticks: { color: '#94a3b8', maxRotation: 0, autoSkipPadding: 12 }, grid: { color: grid } },
        y: { beginAtZero: true, ticks: { color: '#94a3b8' }, grid: { color: grid } }
      };
      if (d.datasets.some(function (s) { return s.axis === 'y2'; })) {
        scales.y2 = { position: 'right', beginAtZero: true, ticks: { color: '#fde68a' }, grid: { drawOnChartArea: false } };
      }
      new Chart(el, {
        type: el.dataset.dpType || 'line',
        data: {
          labels: d.labels,
          datasets: d.datasets.map(function (s) {
            return {
              label: s.label, data: s.data, borderColor: s.color, borderWidth: 2, tension: 0.35,
              backgroundColor: s.fill ? s.color + '33' : s.color, fill: !!s.fill,
              pointBackgroundColor: s.pointColors || s.color, pointRadius: s.pointRadius || 3,
              yAxisID: s.axis || 'y', spanGaps: true, showLine: s.showLine !== false
            };
          })
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: false,
          plugins: { legend: { labels: { color: '#cbd5e1', boxWidth: 10, usePointStyle: true } } },
          scales: scales
        }
      });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
