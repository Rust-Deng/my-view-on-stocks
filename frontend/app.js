(() => {
  "use strict";

  const EVENT_TYPES = {
    EARNINGS: { label: "财报", color: "#f5a623" },
    CPI: { label: "CPI", color: "#ef5350" },
    PPI: { label: "PPI", color: "#ab47bc" },
    NFP: { label: "非农", color: "#42a5f5" },
    ADP: { label: "ADP", color: "#26c6da" },
  };
  const RANGE_POLL_MS = { rt: 30_000, "5d": 300_000, "10d": 300_000, "15d": 300_000, "20d": 300_000 };
  const QUOTE_POLL_MS = 30_000;
  const CHART_RETRY_MS = 10_000;
  const DEFAULT_WATCHLIST = ["AAPL", "NVDA", "TSLA", "MSFT"];
  const MARKET_LABEL = { regular: "盘中", pre: "盘前", post: "盘后", closed: "休市" };

  const store = {
    get(key, fallback) {
      try { const v = JSON.parse(localStorage.getItem("mvs." + key)); return v ?? fallback; }
      catch { return fallback; }
    },
    set(key, value) { localStorage.setItem("mvs." + key, JSON.stringify(value)); },
  };

  const state = {
    watchlist: store.get("watchlist", DEFAULT_WATCHLIST),
    selected: store.get("selected", null),
    range: store.get("range", "rt"),
    filters: store.get("filters", Object.fromEntries(Object.keys(EVENT_TYPES).map((k) => [k, true]))),
    quotes: {},
    history: null,
    events: null,
    timers: {},
  };
  if (!state.watchlist.includes(state.selected)) state.selected = state.watchlist[0] || null;

  const $ = (id) => document.getElementById(id);
  const chart = echarts.init($("chart"), null, { renderer: "canvas" });
  window.addEventListener("resize", () => chart.resize());

  // ---------- formatting ----------
  const nyFmt = (opts) => new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour12: false, ...opts });
  const fTime = nyFmt({ hour: "2-digit", minute: "2-digit" });
  const fMD = nyFmt({ month: "2-digit", day: "2-digit" });
  const fFull = nyFmt({ month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", weekday: "short" });
  const fDateKey = nyFmt({ year: "numeric", month: "2-digit", day: "2-digit" });
  const fBJ = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });

  const num = (v, d = 2) => (v == null || Number.isNaN(v) ? "--" : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const signed = (v, d = 2) => (v == null ? "--" : (v >= 0 ? "+" : "") + num(v, d));
  const cls = (v) => (v == null ? "" : v >= 0 ? "up" : "down");
  const escapeHtml = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function countdown(ms) {
    if (ms <= 0) return "进行中";
    const s = Math.floor(ms / 1000);
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    if (d > 0) return `${d}天 ${h}小时`;
    if (h > 0) return `${h}小时 ${m}分`;
    return `${m}分 ${String(sec).padStart(2, "0")}秒`;
  }

  // ---------- API ----------
  async function api(path) {
    const res = await fetch(path, { cache: "no-store" });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try { msg = (await res.json()).detail || msg; } catch {}
      throw new Error(msg);
    }
    return res.json();
  }

  function setNet(msg) { $("netStatus").textContent = msg || ""; $("netStatus").title = msg || ""; }

  // ---------- watchlist ----------
  function renderCards() {
    const el = $("cards");
    el.innerHTML = "";
    for (const sym of state.watchlist) {
      const q = state.quotes[sym];
      const card = document.createElement("div");
      card.className = "card" + (sym === state.selected ? " active" : "");
      card.innerHTML = `
        <span class="rm" title="移除">×</span>
        <div class="sym">${escapeHtml(sym)}</div>
        ${q && !q.error
          ? `<div class="px">${num(q.price)}</div>
             <div class="chg ${cls(q.changePct)}">${signed(q.change)} (${signed(q.changePct)}%)</div>`
          : `<div class="err">${q?.error ? "暂无数据" : "加载中…"}</div>`}`;
      card.addEventListener("click", (e) => {
        if (e.target.classList.contains("rm")) { removeSymbol(sym); return; }
        selectSymbol(sym);
      });
      el.appendChild(card);
    }
  }

  function addSymbol(raw) {
    const sym = raw.trim().toUpperCase();
    if (!sym || !/^[A-Z0-9.\-^=]{1,15}$/.test(sym)) return;
    if (!state.watchlist.includes(sym)) {
      state.watchlist.push(sym);
      store.set("watchlist", state.watchlist);
    }
    selectSymbol(sym);
    refreshQuotes();
  }

  function removeSymbol(sym) {
    state.watchlist = state.watchlist.filter((s) => s !== sym);
    delete state.quotes[sym];
    store.set("watchlist", state.watchlist);
    if (state.selected === sym) selectSymbol(state.watchlist[0] || null);
    else renderCards();
  }

  function selectSymbol(sym) {
    state.selected = sym;
    store.set("selected", sym);
    state.history = null;
    state.events = null;
    state.chartError = null;
    renderCards();
    renderHeader();
    renderChart();
    refreshChart();
  }

  async function refreshQuotes() {
    if (!state.watchlist.length) return;
    try {
      const res = await api(`/api/quote?symbols=${encodeURIComponent(state.watchlist.join(","))}`);
      for (const q of res.quotes) {
        const prev = state.quotes[q.symbol];
        if (!q.error || !prev || prev.error) state.quotes[q.symbol] = q;
      }
      setMarket(res.marketState);
      const errs = res.quotes.filter((q) => q.error);
      setNet(errs.length === res.quotes.length ? `行情获取失败：${errs[0].error}` : "");
      renderCards();
      renderHeader();
    } catch (e) {
      setNet(`行情获取失败：${e.message}`);
    }
  }

  function setMarket(ms) {
    const b = $("marketBadge");
    b.textContent = MARKET_LABEL[ms] || ms;
    b.className = "badge " + ms;
  }

  // ---------- header ----------
  function renderHeader() {
    const sym = state.selected;
    const q = sym && state.quotes[sym];
    $("symName").textContent = q && !q.error ? `${q.name} · ${sym} · ${q.exchange || ""}` : sym || "请添加股票";
    if (q && !q.error) {
      $("symPrice").textContent = num(q.price);
      const ch = $("symChange");
      ch.textContent = `${signed(q.change)} (${signed(q.changePct)}%)`;
      ch.className = "sym-change " + cls(q.changePct);
      if (q.extLast != null && q.price) {
        const d = q.extLast - q.price;
        $("symExt").innerHTML = `盘前/盘后 ${num(q.extLast)} <span class="${cls(d)}">${signed((d / q.price) * 100)}%</span>`;
      } else {
        $("symExt").textContent = "";
      }
    } else {
      $("symPrice").textContent = "--";
      $("symChange").textContent = "";
      $("symExt").textContent = "";
    }
  }

  // ---------- range + filters ----------
  function renderRanges() {
    for (const b of $("ranges").querySelectorAll("button")) {
      b.classList.toggle("active", b.dataset.range === state.range);
    }
  }

  function renderFilters() {
    const el = $("filters");
    el.innerHTML = "";
    for (const [k, t] of Object.entries(EVENT_TYPES)) {
      const c = document.createElement("span");
      c.className = "chip" + (state.filters[k] ? "" : " off");
      c.innerHTML = `<span class="dot" style="background:${t.color}"></span>${t.label}`;
      c.addEventListener("click", () => {
        state.filters[k] = !state.filters[k];
        store.set("filters", state.filters);
        renderFilters();
        renderChart();
        renderEventLists();
      });
      el.appendChild(c);
    }
  }

  // ---------- events ----------
  const visible = (e) => state.filters[e.type] !== false;
  const shortTitle = (e) => (e.type === "EARNINGS" ? "财报" : EVENT_TYPES[e.type]?.label || e.type);

  function eventItem(e, withCountdown) {
    const t = EVENT_TYPES[e.type] || { color: "#888" };
    const when = e.time ? `${fFull.format(e.t)} ET · 北京 ${fBJ.format(e.t)}` : `${e.date}（时间待定）`;
    return `<li>
      <span class="dot" style="background:${t.color}"></span>
      <span class="ev-title">${escapeHtml(e.title)}${e.estimated ? ' <span class="muted">(预估)</span>' : ""}</span>
      ${withCountdown ? `<span class="ev-count" data-t="${e.t}">${countdown(e.t - Date.now())}</span>` : "<span></span>"}
      <span class="ev-when">${escapeHtml(when)}</span>
      ${e.detail ? `<span class="ev-detail">${escapeHtml(e.detail)}</span>` : ""}
    </li>`;
  }

  function renderEventLists() {
    const ev = state.events;
    const up = ev ? ev.upcoming.filter(visible) : [];
    const inr = ev ? ev.inRange.filter(visible).slice().reverse() : [];
    $("upcoming").innerHTML = up.length ? up.map((e) => eventItem(e, true)).join("") : `<li class="empty">${ev ? "暂无" : "加载中…"}</li>`;
    $("inRange").innerHTML = inr.length ? inr.map((e) => eventItem(e, false)).join("") : `<li class="empty">${ev ? "本区间无事件" : "加载中…"}</li>`;
  }

  function tickCountdowns() {
    for (const el of document.querySelectorAll(".ev-count[data-t]")) {
      el.textContent = countdown(Number(el.dataset.t) - Date.now());
    }
    $("clock").textContent = `美东 ${fFull.format(Date.now())}`;
  }

  /** Map an event time to a bar index; after-close events stay on their own day. */
  function eventIndex(points, t) {
    if (!points.length || t > points[points.length - 1].t + 15 * 60_000) return -1;
    let lo = 0, hi = points.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (points[mid].t < t) lo = mid + 1; else hi = mid; }
    if (points[lo].t < t) return lo;
    const dayKey = fDateKey.format(t);
    if (fDateKey.format(points[lo].t) !== dayKey && lo > 0 && fDateKey.format(points[lo - 1].t) === dayKey) return lo - 1;
    return lo;
  }

  // ---------- chart ----------
  function sessionAreas(points) {
    const areas = [];
    let start = null;
    for (let i = 0; i < points.length; i++) {
      const ext = points[i].s && points[i].s !== "regular";
      if (ext && start === null) start = i;
      if ((!ext || i === points.length - 1) && start !== null) {
        const end = ext ? i : i - 1;
        areas.push([
          { xAxis: start, itemStyle: { color: "rgba(139,148,158,0.08)" } },
          { xAxis: end },
        ]);
        start = null;
      }
    }
    return areas;
  }

  function renderChart() {
    const h = state.history;
    const msg = $("chartMsg");
    if (!h || !h.points.length) {
      chart.clear();
      msg.textContent = state.chartError
        ? `数据获取失败，正在自动重试…\n${state.chartError}`
        : h ? "暂无数据" : state.selected ? "加载中…" : "请先添加股票";
      msg.classList.remove("hidden");
      return;
    }
    msg.classList.add("hidden");

    const pts = h.points;
    const isRt = state.range === "rt";
    const base = isRt && h.prevClose ? h.prevClose : pts[0].o;
    const last = pts[pts.length - 1].c;
    const color = last >= base ? "#26a69a" : "#ef5350";
    const labelFmt = isRt ? fTime : fMD;

    const evByIdx = new Map();
    for (const e of (state.events?.inRange || []).filter(visible)) {
      const idx = eventIndex(pts, e.t);
      if (idx < 0) continue;
      if (!evByIdx.has(idx)) evByIdx.set(idx, []);
      evByIdx.get(idx).push(e);
    }

    const eventLines = [...evByIdx.entries()].map(([idx, evs]) => {
      const c = EVENT_TYPES[evs[0].type]?.color || "#888";
      return {
        xAxis: idx,
        lineStyle: { color: c, type: "solid", width: 1.2, opacity: 0.9 },
        label: {
          show: true, position: "end", color: "#fff", backgroundColor: c,
          padding: [2, 5], borderRadius: 3, fontSize: 11,
          formatter: [...new Set(evs.map(shortTitle))].join("/"),
        },
      };
    });
    if (isRt && h.prevClose) {
      eventLines.push({
        yAxis: h.prevClose,
        lineStyle: { color: "#8b949e", type: "dashed", width: 1 },
        label: { show: true, position: "insideEndTop", color: "#8b949e", formatter: `昨收 ${num(h.prevClose)}` },
      });
    }

    // Day separators for multi-day ranges.
    const dayBreaks = [];
    if (!isRt) {
      for (let i = 1; i < pts.length; i++) {
        if (fDateKey.format(pts[i].t) !== fDateKey.format(pts[i - 1].t)) dayBreaks.push(i);
      }
    }
    const dayStarts = new Set(dayBreaks);

    const closes = pts.map((p) => p.c);
    let lo = Math.min(...closes), hi = Math.max(...closes);
    if (isRt && h.prevClose) { lo = Math.min(lo, h.prevClose); hi = Math.max(hi, h.prevClose); }
    const pad = (hi - lo) * 0.08 || hi * 0.01;

    chart.setOption({
      backgroundColor: "transparent",
      animation: false,
      grid: [
        { left: 60, right: 60, top: 30, height: "64%" },
        { left: 60, right: 60, top: "78%", height: "14%" },
      ],
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", label: { backgroundColor: "#2a3240" } },
        backgroundColor: "rgba(22,27,34,0.96)",
        borderColor: "#2a3240",
        textStyle: { color: "#e6edf3", fontSize: 12 },
        formatter: (params) => {
          const i = params[0].dataIndex;
          const p = pts[i];
          const chg = ((p.c - base) / base) * 100;
          let html = `<div style="margin-bottom:4px"><b>${fFull.format(p.t)} ET</b> <span style="color:#8b949e">北京 ${fBJ.format(p.t)}</span></div>
            <div>价格 <b>${num(p.c)}</b> <span class="${cls(chg)}" style="color:${chg >= 0 ? "#26a69a" : "#ef5350"}">${signed(chg)}%</span></div>
            <div style="color:#8b949e">开 ${num(p.o)} 高 ${num(p.h)} 低 ${num(p.l)} 量 ${p.v.toLocaleString()}</div>`;
          if (p.s && p.s !== "regular") html += `<div style="color:#f5a623">${p.s === "pre" ? "盘前" : "盘后"}</div>`;
          for (const e of evByIdx.get(i) || []) {
            const c = EVENT_TYPES[e.type]?.color;
            html += `<div style="margin-top:6px;border-left:3px solid ${c};padding-left:6px">
              <b>${escapeHtml(e.title)}</b> ${e.time ? escapeHtml(e.time) + " ET" : ""}<br/>
              <span style="color:#8b949e">${escapeHtml(e.detail || "")}</span></div>`;
          }
          return html;
        },
      },
      xAxis: [0, 1].map((gi) => ({
        type: "category",
        gridIndex: gi,
        data: pts.map((p) => p.t),
        boundaryGap: gi === 1,
        axisLine: { lineStyle: { color: "#2a3240" } },
        axisTick: { show: false },
        axisLabel: gi === 0 ? {
          color: "#8b949e", hideOverlap: true,
          formatter: (v) => labelFmt.format(Number(v)),
          interval: isRt ? "auto" : (i) => i === 0 || dayStarts.has(i),
        } : { show: false },
        splitLine: { show: false },
        axisPointer: { label: { formatter: ({ value }) => fFull.format(Number(value)) } },
      })),
      yAxis: [
        {
          scale: true, gridIndex: 0, position: "right",
          min: (lo - pad).toFixed(2), max: (hi + pad).toFixed(2),
          axisLabel: { color: "#8b949e" },
          splitLine: { lineStyle: { color: "rgba(42,50,64,0.6)" } },
        },
        {
          gridIndex: 1, position: "right", splitNumber: 2,
          axisLabel: { color: "#8b949e", formatter: (v) => (v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(0) + "K" : v) },
          splitLine: { show: false },
        },
      ],
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1], minValueSpan: 20 }],
      series: [
        {
          name: "价格", type: "line", data: closes, showSymbol: false, smooth: false,
          lineStyle: { color, width: 1.6 },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: color + "55" }, { offset: 1, color: color + "00" },
            ]),
          },
          markLine: { symbol: ["none", "none"], silent: true, animation: false, data: eventLines },
          markArea: isRt ? { silent: true, data: sessionAreas(pts) } : undefined,
        },
        {
          name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          data: pts.map((p, i) => ({
            value: p.v,
            itemStyle: { color: (i === 0 ? p.c >= p.o : p.c >= pts[i - 1].c) ? "rgba(38,166,154,0.55)" : "rgba(239,83,80,0.55)" },
          })),
          markLine: dayBreaks.length ? {
            symbol: ["none", "none"], silent: true, animation: false, label: { show: false },
            lineStyle: { color: "rgba(139,148,158,0.25)", type: "dotted" },
            data: dayBreaks.map((i) => ({ xAxis: i })),
          } : undefined,
        },
      ],
    }, true);
  }

  async function refreshChart() {
    const sym = state.selected, rng = state.range;
    if (!sym) { renderChart(); renderEventLists(); return; }
    try {
      const [h, ev] = await Promise.all([
        api(`/api/history/${encodeURIComponent(sym)}?range=${rng}`),
        api(`/api/events/${encodeURIComponent(sym)}?range=${rng}`).catch(() => null),
      ]);
      if (sym !== state.selected || rng !== state.range) return;
      state.history = h;
      state.chartError = null;
      if (ev) state.events = ev;
      setMarket(h.marketState);
      $("updated").textContent = `更新于 ${new Date(h.updated).toLocaleTimeString("zh-CN", { hour12: false })}`;
    } catch (e) {
      if (sym !== state.selected || rng !== state.range) return;
      state.chartError = e.message;
      if (!state.history) state.history = { points: [] };
      clearTimeout(state.timers.retry);
      state.timers.retry = setTimeout(refreshChart, CHART_RETRY_MS);
    }
    renderChart();
    renderEventLists();
  }

  // ---------- polling ----------
  function schedule() {
    clearInterval(state.timers.chart);
    clearInterval(state.timers.quotes);
    if (document.hidden) return;
    state.timers.chart = setInterval(refreshChart, RANGE_POLL_MS[state.range]);
    state.timers.quotes = setInterval(refreshQuotes, QUOTE_POLL_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { refreshQuotes(); refreshChart(); }
    schedule();
  });

  $("ranges").addEventListener("click", (e) => {
    const r = e.target.dataset?.range;
    if (!r || r === state.range) return;
    state.range = r;
    store.set("range", r);
    state.history = null;
    state.events = null;
    state.chartError = null;
    renderRanges();
    renderChart();
    refreshChart();
    schedule();
  });

  $("addForm").addEventListener("submit", (e) => {
    e.preventDefault();
    addSymbol($("addInput").value);
    $("addInput").value = "";
  });

  // ---------- boot ----------
  renderRanges();
  renderFilters();
  renderCards();
  renderHeader();
  renderEventLists();
  tickCountdowns();
  setInterval(tickCountdowns, 1000);
  refreshQuotes();
  refreshChart();
  schedule();
})();
