/* Comfy gauges: soft dials and rings, drawn as inline SVG.
 *   fuel gauge   quota left in the fullest window (a ring)
 *   speedometer  tokens per hour now, against the busiest hour this week
 *   odometer     tokens in the last 30 days
 *   warning      a light that glows when the agent is near its limit or down
 */
(function () {
  const fmt = HubGauges.fmt;
  const SVG = "http://www.w3.org/2000/svg";

  function svg(viewBox, parts) {
    const node = document.createElementNS(SVG, "svg");
    node.setAttribute("viewBox", viewBox);
    node.setAttribute("aria-hidden", "true");
    parts.forEach(function (part) { node.appendChild(part); });
    return node;
  }

  function shape(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    return node;
  }

  function gauge(title, drawing, value, detail) {
    const box = fmt.el("div", "gauge");
    box.appendChild(drawing);
    box.appendChild(fmt.el("div", "gauge-value", value));
    box.appendChild(fmt.el("div", "gauge-title muted", detail ? title + " · " + detail : title));
    return box;
  }

  // A ring filled to `frac` (0..1); null draws the empty track only.
  function ring(frac, hot) {
    const r = 15.9155;      // circumference 100, so dasharray is in percent
    const parts = [shape("circle", { cx: 20, cy: 20, r: r, fill: "none", "stroke-width": 5, style: "stroke: var(--bg)" })];
    if (frac !== null) {
      parts.push(shape("circle", {
        cx: 20, cy: 20, r: r, fill: "none", "stroke-width": 5, "stroke-linecap": "round",
        "stroke-dasharray": (Math.max(frac, 0.001) * 100).toFixed(1) + " 100",
        transform: "rotate(-90 20 20)",
        style: "stroke: var(" + (hot ? "--accent" : "--muted") + ")",
      }));
    }
    return svg("0 0 40 40", parts);
  }

  // A half dial with a needle at `frac` (0..1).
  function dial(frac) {
    const angle = Math.PI * (1 - Math.min(Math.max(frac, 0), 1));
    const x = 25 + 18 * Math.cos(angle);
    const y = 25 - 18 * Math.sin(angle);
    return svg("0 0 50 28", [
      shape("path", { d: "M 5 25 A 20 20 0 0 1 45 25", fill: "none", "stroke-width": 4, "stroke-linecap": "round", style: "stroke: var(--bg)" }),
      shape("line", { x1: 25, y1: 25, x2: x.toFixed(2), y2: y.toFixed(2), "stroke-width": 2, "stroke-linecap": "round", style: "stroke: var(--accent)" }),
      shape("circle", { cx: 25, cy: 25, r: 2.5, style: "fill: var(--text)" }),
    ]);
  }

  function light(on) {
    return svg("0 0 20 20", [shape("circle", {
      cx: 10, cy: 10, r: 7, class: on ? "warning-on" : "",
      style: on ? "fill: var(--accent)" : "fill: var(--bg); stroke: var(--muted)",
    })]);
  }

  HubGauges.register("dial", {
    render: function (el, usage) {
      const head = fmt.el("div", "gauge-head");
      head.appendChild(fmt.el("strong", "", usage.agent));
      head.appendChild(fmt.el("span", "muted", usage.confidence));
      el.appendChild(head);

      const row = fmt.el("div", "gauge-row");
      const fuel = fmt.fuelWindow(usage);
      if (fuel && fuel.pct_used !== null) {
        const left = 1 - fuel.pct_used;
        const resets = fuel.resets_at ? "resets " + fmt.clock(fuel.resets_at) : "";
        row.appendChild(gauge("fuel " + fuel.name, ring(left, usage.near_limit), Math.round(left * 100) + "% left", resets));
      } else if (fuel && fmt.unread(usage, fuel.name)) {
        row.appendChild(gauge("fuel " + fuel.name, ring(null), "no reading"));
      } else if (fuel) {
        row.appendChild(gauge("fuel " + fuel.name, ring(null), fmt.tokens(fuel.tokens_used), "no limit known"));
      }
      const peak = Math.max(usage.peak_rate_per_hour, 1);
      row.appendChild(gauge("speed", dial(usage.burn_rate_per_hour / peak), fmt.tokens(usage.burn_rate_per_hour) + "/h",
        "peak " + fmt.tokens(usage.peak_rate_per_hour)));
      const odo = fmt.el("div", "odometer", String(usage.tokens_month).padStart(9, "0"));
      const odoBox = fmt.el("div", "gauge");
      odoBox.appendChild(odo);
      odoBox.appendChild(fmt.el("div", "gauge-title muted", "30 days"));
      row.appendChild(odoBox);
      const warning = fmt.warning(usage);
      row.appendChild(gauge("warning", light(Boolean(warning)), warning || "ok"));
      el.appendChild(row);
      el.title = usage.note || "";
    },
  });
})();
