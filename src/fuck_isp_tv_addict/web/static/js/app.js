const $id = (id) => document.getElementById(id);
let mainChart = null;
const miniCharts = {};
let currentRange = document.body.dataset.range || "1h";

const RANGE_META = {
  "30s": { label: "30 秒", every: 1, unit: "s" },
  "1m": { label: "1 分钟", every: 1, unit: "s" },
  "1h": { label: "1 小时", every: 5, unit: "s" },
  "12h": { label: "12 小时", every: 60, unit: "s" },
  "24h": { label: "24 小时", every: 120, unit: "m", div: 60 },
  "1w": { label: "1 周", every: 900, unit: "m", div: 60 },
  "30d": { label: "30 天", every: 3600, unit: "h", div: 3600 },
};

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
  $id("status-text").textContent = ok ? "🟢 运行中" : "🔴 连接断开";
}

const STATUS_META = {
  playing: { icon: "🟢", label: "播放中", cls: "st-playing" },
  paused: { icon: "🟡", label: "已暂停", cls: "st-paused" },
  blank: { icon: "⚪", label: "停播/缓冲", cls: "st-blank" },
  error: { icon: "❔", label: "探测失败", cls: "st-unknown" },
  unknown: { icon: "⏳", label: "检测中", cls: "st-unknown" },
};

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
    const status = document.createElement("td");
    const meta = STATUS_META[ch.status] || STATUS_META.unknown;
    status.textContent = `${meta.icon} ${meta.label}`;
    status.className = "status-cell " + meta.cls;
    const bytes = document.createElement("td");
    bytes.textContent = ch.bytes_h;
    bytes.className = "num";
    tr.append(name, url, status, bytes);
    tbody.appendChild(tr);
  }
}

function renderMetaChips(d) {
  $id("stat-browser-restarts").textContent = d.browser_restarts;
  $id("stat-resets").textContent = d.stats_resets;
  const chip = $id("chip-last-recycle");
  if (d.last_recycle_ts) {
    chip.hidden = false;
    $id("stat-last-recycle").textContent = new Date(
      d.last_recycle_ts * 1000
    ).toLocaleString();
  } else {
    chip.hidden = true;
  }
}

function applyCards(d) {
  $id("stat-total").textContent = d.total_bytes_h;
  $id("stat-rate").textContent = d.rate_mbps.toFixed(2) + " Mbps";
  $id("stat-memory").textContent = d.memory_mb.toFixed(1) + " MB";
  $id("stat-uptime").textContent = fmtUptime(d.uptime_seconds);
  $id("stat-tabs").textContent = d.active_tabs;
  $id("stat-db").textContent = d.db_bytes_h;
  $id("stat-db-sub").textContent =
    `/ ${d.db_max_mb} MB · 保留 ${d.db_max_age_days} 天`;
  renderMetaChips(d);
  renderChannels(d.channels);
  setStatus(true);
}

function renderSeries(chart, series) {
  if (!chart) return;
  chart.data.labels = series.labels;
  chart.data.datasets[0].data = series.data;
  chart.update();
}

function renderRangeLabel() {
  const meta = RANGE_META[currentRange];
  if (!meta) return;
  const everyText = meta.unit === "s" ? meta.every + "s" : (meta.every / meta.div) + meta.unit;
  $id("range-label").textContent = meta.label;
  $id("range-interval").textContent = "采样 " + everyText;
  document.querySelectorAll(".range-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.value === currentRange);
  });
}

async function changeRange(key) {
  try {
    const resp = await fetch("/api/range", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ range: key }),
    });
    if (!resp.ok) throw new Error(resp.status);
    const d = await resp.json();
    currentRange = d.range;
    renderRangeLabel();
    const snap = await fetch("/api/stats", { cache: "no-store" });
    const data = await snap.json();
    renderAllCharts(data.series);
  } catch (err) {
    setStatus(false);
  }
}

function renderAllCharts(seriesByRange) {
  const series = seriesByRange[currentRange] || {};
  renderSeries(mainChart, series.total || { labels: [], data: [] });
  for (const key of Object.keys(miniCharts)) {
    renderSeries(miniCharts[key], series[key] || { labels: [], data: [] });
  }
}

function windowMax() {
  return 720;
}

function appendPoints(chart, pts) {
  if (!chart || !pts) return;
  for (const [label, value] of pts) {
    chart.data.labels.push(label);
    chart.data.datasets[0].data.push(value);
  }
  const max = windowMax();
  if (chart.data.labels.length > max) {
    const drop = chart.data.labels.length - max;
    chart.data.labels.splice(0, drop);
    chart.data.datasets[0].data.splice(0, drop);
  }
  chart.update();
}

function applyStreamData(d) {
  try {
    applyCards(d);
  } catch (err) {
    console.warn("cards render error", err, d);
  }
  try {
    if (d.series) {
      renderAllCharts(d.series);
    } else if (d.points) {
      appendPoints(mainChart, d.points.total);
      for (const key of Object.keys(miniCharts)) {
        appendPoints(miniCharts[key], d.points[key]);
      }
    }
  } catch (err) {
    console.warn("chart render error", err, d);
  }
}

function initRangePicker() {
  const menu = $id("range-menu");
  const btn = $id("range-btn");
  menu.innerHTML = "";
  for (const [key, meta] of Object.entries(RANGE_META)) {
    const item = document.createElement("div");
    item.className = "range-item";
    item.dataset.value = key;
    item.textContent = meta.label;
    item.addEventListener("click", () => {
      menu.hidden = true;
      if (key !== currentRange) changeRange(key);
    });
    menu.appendChild(item);
  }
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    menu.hidden = !menu.hidden;
  });
  document.addEventListener("click", () => {
    menu.hidden = true;
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  renderRangeLabel();
}

function makeChart(ctx, label, maxTicks = 8) {
  return new Chart(ctx, {
    type: "line",
    data: {
      labels: [],
      datasets: [
        {
          label,
          data: [],
          borderColor: "#e4393c",
          backgroundColor: "rgba(228, 57, 60, 0.15)",
          fill: true,
          tension: 0.3,
          pointRadius: 0,
          pointHoverRadius: 4,
          borderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 400, easing: "easeOutQuart" },
      plugins: {
        legend: { labels: { color: "#9ca3af" } },
        tooltip: { intersect: false, mode: "index" },
      },
      scales: {
        x: {
          ticks: { color: "#6b7280", maxTicksLimit: maxTicks, maxRotation: 0 },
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

function initCharts() {
  mainChart = makeChart($id("rate-chart"), "下行速率 (Mbps)");
  document.querySelectorAll("[data-chart]").forEach((panel) => {
    const key = panel.dataset.chart;
    const name = panel.dataset.name || key;
    const label = key === "memory" ? `${name} (MB)` : `${name} 速率 (Mbps)`;
    miniCharts[key] = makeChart($id(`chart-${key}`), label, 4);
  });
}

async function loadInitial() {
  try {
    const resp = await fetch("/api/stats", { cache: "no-store" });
    const d = await resp.json();
    applyCards(d);
    renderAllCharts(d.series);
  } catch (err) {
    setStatus(false);
  }
}

function connectStream() {
  const es = new EventSource("/api/stream");
  es.onopen = () => setStatus(true);
  es.addEventListener("error", () => {
    setStatus(false);
  });
  es.addEventListener("hello", (e) => {
    const d = JSON.parse(e.data);
    currentRange = d.range || currentRange;
    renderRangeLabel();
  });
  es.addEventListener("range", (e) => {
    const d = JSON.parse(e.data);
    currentRange = d.range;
    renderRangeLabel();
  });
  es.onmessage = (e) => {
    setStatus(true);
    try {
      applyStreamData(JSON.parse(e.data));
    } catch (err) {
      console.warn("bad frame", err);
    }
  };
}

document.addEventListener("DOMContentLoaded", () => {
  initCharts();
  initRangePicker();
  loadInitial();
  connectStream();
});
