const $id = (id) => document.getElementById(id);
let rateChart = null;

function fmtBytes(n) {
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / 1048576).toFixed(2) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}

function fmtUptime(total) {
  const d = Math.floor(total / 86400);
  const h = Math.floor((total % 86400) / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (x) => String(x).padStart(2, "0");
  const clock = `${pad(h)}:${pad(m)}:${pad(s)}`;
  return d > 0 ? `${d}天 ${clock}` : clock;
}

function setStatus(ok) {
  const dot = $id("status-dot");
  dot.classList.toggle("ok", ok);
  dot.classList.toggle("bad", !ok);
  $id("status-text").textContent = ok ? "运行中" : "连接断开";
}

function renderChannels(channels) {
  const tbody = $id("channels-body");
  tbody.innerHTML = "";
  for (const ch of channels) {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.textContent = ch.name;
    const url = document.createElement("td");
    url.textContent = ch.url;
    url.className = "url-cell";
    const bytes = document.createElement("td");
    bytes.textContent = ch.bytes_h;
    bytes.className = "num";
    tr.append(name, url, bytes);
    tbody.appendChild(tr);
  }
}

function updateChart(history) {
  rateChart.data.labels = history.map((p) => p.t);
  rateChart.data.datasets[0].data = history.map((p) => p.mbps);
  rateChart.update("none");
}

async function refresh() {
  try {
    const resp = await fetch("/api/stats", { cache: "no-store" });
    if (!resp.ok) throw new Error(resp.status);
    const d = await resp.json();
    $id("stat-total").textContent = d.total_bytes_h;
    $id("stat-rate").textContent = d.rate_mbps.toFixed(2) + " Mbps";
    $id("stat-memory").textContent = d.memory_mb.toFixed(1) + " MB";
    $id("stat-uptime").textContent = fmtUptime(d.uptime_seconds);
    $id("stat-tabs").textContent = d.active_tabs;
    renderChannels(d.channels);
    updateChart(d.rate_history);
    setStatus(true);
  } catch (err) {
    setStatus(false);
  }
}

function initChart() {
  const ctx = $id("rate-chart");
  rateChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: [],
      datasets: [
        {
          label: "下行速率 (Mbps)",
          data: [],
          borderColor: "#4ade80",
          backgroundColor: "rgba(74, 222, 128, 0.12)",
          fill: true,
          tension: 0.3,
          pointRadius: 0,
          borderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { labels: { color: "#9ca3af" } } },
      scales: {
        x: {
          ticks: { color: "#6b7280", maxTicksLimit: 10 },
          grid: { color: "rgba(255, 255, 255, 0.05)" },
        },
        y: {
          beginAtZero: true,
          ticks: { color: "#6b7280" },
          grid: { color: "rgba(255, 255, 255, 0.05)" },
        },
      },
    },
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const interval = parseInt(document.body.dataset.interval || "3", 10) * 1000;
  initChart();
  refresh();
  setInterval(refresh, interval);
});
