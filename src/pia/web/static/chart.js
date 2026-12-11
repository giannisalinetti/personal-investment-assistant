/** Price chart for the dashboard detail row: close + EMA 50/200, target/stop reference lines. */
(function () {
  const RANGES = [
    ["1m", "1M"],
    ["3m", "3M"],
    ["6m", "6M"],
    ["1y", "1Y"],
  ];
  const SERIES = [
    { key: "c", label: "Close", cls: "s1" },
    { key: "e50", label: "EMA 50", cls: "s2" },
    { key: "e200", label: "EMA 200", cls: "s3" },
  ];
  const SYMBOLS = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
  const HEIGHT = 240;
  const PAD = { top: 12, right: 92, bottom: 26, left: 52 };
  const cache = new Map(); // `${ticker}|${range}` -> Promise<payload>
  const selectedRange = new Map(); // ticker -> range key

  function esc(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function money(value, currency) {
    if (value == null) return "—";
    const digits = Math.abs(value) >= 100 ? 0 : 2;
    const amount = Number(value).toLocaleString(undefined, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    const symbol = SYMBOLS[currency];
    return symbol ? `${symbol}${amount}` : `${amount} ${currency || ""}`.trim();
  }

  function load(ticker, range) {
    const key = `${ticker}|${range}`;
    if (!cache.has(key)) {
      const query = window.piaTokenQuery?.() || "";
      const sep = query ? "&" : "?";
      const promise = fetch(`/api/chart/${encodeURIComponent(ticker)}${query}${sep}range=${range}`, {
        headers: window.piaAuthHeaders?.() || {},
      }).then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `Chart unavailable (HTTP ${res.status})`);
        return data;
      });
      promise.catch(() => cache.delete(key)); // allow retry after an error
      cache.set(key, promise);
    }
    return cache.get(key);
  }

  /** ~n "nice" ticks covering [min, max]. */
  function niceTicks(min, max, n) {
    const span = max - min || Math.abs(max) || 1;
    const raw = span / n;
    const mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
    const ticks = [];
    for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) ticks.push(v);
    return ticks;
  }

  function dateLabel(iso, withYear) {
    const d = new Date(iso + "T00:00:00");
    return d.toLocaleDateString(undefined, withYear ? { month: "short", year: "2-digit" } : { day: "numeric", month: "short" });
  }

  function draw(host, payload, levels) {
    const points = payload.points || [];
    if (points.length < 2) {
      host.querySelector(".chart-plot").innerHTML = `<p class="muted">Not enough price history.</p>`;
      return;
    }
    const currency = levels.currency;
    const refs = [
      ["Target", levels.target],
      ["Stop", levels.stop],
    ].filter(([, v]) => v != null);

    const width = Math.max(320, host.clientWidth || 640);
    const iw = width - PAD.left - PAD.right;
    const ih = HEIGHT - PAD.top - PAD.bottom;

    const values = [];
    for (const p of points) for (const s of SERIES) if (p[s.key] != null) values.push(p[s.key]);
    for (const [, v] of refs) values.push(v);
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    const pad = (hi - lo) * 0.06 || hi * 0.02 || 1;
    lo -= pad;
    hi += pad;
    const ticks = niceTicks(lo, hi, 4);

    const x = (i) => PAD.left + (i / (points.length - 1)) * iw;
    const y = (v) => PAD.top + (1 - (v - lo) / (hi - lo)) * ih;

    let svg = "";
    // Grid + y labels
    for (const t of ticks) {
      if (t < lo || t > hi) continue;
      svg += `<line class="grid" x1="${PAD.left}" x2="${PAD.left + iw}" y1="${y(t)}" y2="${y(t)}"/>`;
      svg += `<text class="axis" x="${PAD.left - 8}" y="${y(t)}" text-anchor="end" dominant-baseline="middle">${esc(money(t, currency))}</text>`;
    }
    // X labels: ~5 evenly spaced dates
    const long = payload.range === "1y" || payload.range === "6m";
    const xCount = Math.min(5, points.length);
    for (let k = 0; k < xCount; k++) {
      const i = Math.round((k / (xCount - 1)) * (points.length - 1));
      const anchor = k === 0 ? "start" : k === xCount - 1 ? "end" : "middle";
      svg += `<text class="axis" x="${x(i)}" y="${HEIGHT - 6}" text-anchor="${anchor}">${esc(dateLabel(points[i].d, long))}</text>`;
    }
    // Reference lines (under the data), labelled with name + value at the right end
    for (const [name, v] of refs) {
      svg += `<line class="ref" x1="${PAD.left}" x2="${PAD.left + iw}" y1="${y(v)}" y2="${y(v)}"/>`;
      svg += `<text class="ref-label" x="${PAD.left + iw + 6}" y="${y(v)}" dominant-baseline="middle">${name} ${esc(money(v, currency))}</text>`;
    }
    // Series lines, EMAs first so Close sits on top
    for (const s of [...SERIES].reverse()) {
      let d = "";
      let pen = false;
      points.forEach((p, i) => {
        const v = p[s.key];
        if (v == null) {
          pen = false;
          return;
        }
        d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
        pen = true;
      });
      if (d) svg += `<path class="line ${s.cls}" d="${d}"/>`;
    }
    const last = points.length - 1;
    svg += `<circle class="dot s1" cx="${x(last)}" cy="${y(points[last].c)}" r="4"/>`;
    // Crosshair layer
    svg += `<g class="cross" display="none"><line class="cross-line" y1="${PAD.top}" y2="${PAD.top + ih}"/>`;
    for (const s of SERIES) svg += `<circle class="dot ${s.cls}" data-key="${s.key}" r="4"/>`;
    svg += `</g><rect class="hit" x="${PAD.left}" y="${PAD.top}" width="${iw}" height="${ih}"/>`;

    const plot = host.querySelector(".chart-plot");
    plot.innerHTML = `<svg viewBox="0 0 ${width} ${HEIGHT}" width="100%" height="${HEIGHT}" tabindex="0" role="img"
        aria-label="${esc(payload.ticker)} daily close with EMA 50 and EMA 200 — use arrow keys to inspect">${svg}</svg>
      <div class="chart-tip" hidden></div>`;

    const svgEl = plot.querySelector("svg");
    const cross = svgEl.querySelector(".cross");
    const tip = plot.querySelector(".chart-tip");
    let current = null;

    function show(i) {
      current = Math.max(0, Math.min(last, i));
      const p = points[current];
      const cx = x(current);
      cross.removeAttribute("display");
      const line = cross.querySelector(".cross-line");
      line.setAttribute("x1", cx);
      line.setAttribute("x2", cx);
      for (const dot of cross.querySelectorAll(".dot")) {
        const v = p[dot.dataset.key];
        dot.setAttribute("display", v == null ? "none" : "inline");
        if (v != null) {
          dot.setAttribute("cx", cx);
          dot.setAttribute("cy", y(v));
        }
      }
      let rows = SERIES.map(
        (s) => `<div><span class="swatch ${s.cls}"></span>${s.label}<b>${esc(money(p[s.key], currency))}</b></div>`
      ).join("");
      rows += refs.map(([name, v]) => `<div><span class="swatch ref"></span>${name}<b>${esc(money(v, currency))}</b></div>`).join("");
      tip.innerHTML = `<div class="tip-date">${esc(new Date(p.d + "T00:00:00").toLocaleDateString())}</div>${rows}`;
      tip.hidden = false;
      const scale = svgEl.clientWidth / width || 1;
      const px = cx * scale;
      const left = px + 12 + tip.offsetWidth > plot.clientWidth ? px - 12 - tip.offsetWidth : px + 12;
      tip.style.left = `${Math.max(0, left)}px`;
    }

    function hide() {
      current = null;
      cross.setAttribute("display", "none");
      tip.hidden = true;
    }

    svgEl.addEventListener("pointermove", (ev) => {
      const rect = svgEl.getBoundingClientRect();
      const sx = ((ev.clientX - rect.left) / rect.width) * width;
      show(Math.round(((sx - PAD.left) / iw) * last));
    });
    svgEl.addEventListener("pointerleave", hide);
    svgEl.addEventListener("blur", hide);
    svgEl.addEventListener("keydown", (ev) => {
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      ev.preventDefault();
      ev.stopPropagation();
      show(current == null ? last : current + (ev.key === "ArrowRight" ? 1 : -1));
    });
    // Keep row-toggle clicks from firing when interacting with the chart.
    svgEl.addEventListener("click", (ev) => ev.stopPropagation());

    host.querySelector(".chart-table").innerHTML = `<details><summary>Data table</summary>
      <div class="chart-table-scroll"><table><thead><tr><th>Date</th>${SERIES.map((s) => `<th>${s.label}</th>`).join("")}</tr></thead>
      <tbody>${points
        .slice()
        .reverse()
        .map((p) => `<tr><td>${esc(p.d)}</td>${SERIES.map((s) => `<td>${esc(money(p[s.key], currency))}</td>`).join("")}</tr>`)
        .join("")}</tbody></table></div></details>`;
  }

  /** Render the chart for `ticker` into `host`. `levels` = {currency, target, stop}. */
  function mount(host, ticker, levels) {
    const range = selectedRange.get(ticker) || "6m";
    const buttons = RANGES.map(
      ([key, label]) =>
        `<button type="button" class="seg${key === range ? " active" : ""}" data-range="${key}" aria-pressed="${key === range}">${label}</button>`
    ).join("");
    const legend = SERIES.map((s) => `<span><span class="swatch ${s.cls}"></span>${s.label}</span>`).join("");
    host.innerHTML = `<div class="chart-controls"><div class="segmented" role="group" aria-label="Chart range">${buttons}</div>
      <div class="chart-legend">${legend}</div></div>
      <div class="chart-plot"><p class="muted">Loading chart…</p></div><div class="chart-table"></div>`;

    host.querySelector(".segmented").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const btn = ev.target.closest("button[data-range]");
      if (!btn) return;
      selectedRange.set(ticker, btn.dataset.range);
      mount(host, ticker, levels);
    });

    load(ticker, range)
      .then((payload) => {
        if (host.isConnected) draw(host, payload, levels || {});
      })
      .catch((err) => {
        if (host.isConnected) host.querySelector(".chart-plot").innerHTML = `<p class="muted">${esc(err.message)}</p>`;
      });
  }

  window.piaPriceChart = { mount };
})();
