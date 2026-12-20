/* Hackers gauges: the same data as terminal output.
 *   FUEL   an ASCII bar of quota left in the fullest window
 *   SPEED  tokens per hour, with a scrolling token ticker
 *   ODO    tokens in the last 30 days
 *   QUOTA CRITICAL blinks when the agent is near its limit; OFFLINE when down
 */
(function () {
  const fmt = HubGauges.fmt;
  const WIDTH = 20;

  function bar(frac) {
    const full = Math.round(Math.min(Math.max(frac, 0), 1) * WIDTH);
    return "[" + "#".repeat(full) + ".".repeat(WIDTH - full) + "]";
  }

  function line(label, text, className) {
    const row = fmt.el("div", "term-line" + (className ? " " + className : ""));
    row.appendChild(fmt.el("span", "term-label", label.padEnd(6)));
    row.appendChild(fmt.el("span", "", text));
    return row;
  }

  HubGauges.register("terminal", {
    render: function (el, usage) {
      el.appendChild(line("$", "usage --agent " + usage.agent + "  [" + usage.confidence + "]"));
      const fuel = fmt.fuelWindow(usage);
      if (fuel && fuel.pct_used !== null) {
        const left = 1 - fuel.pct_used;
        const resets = fuel.resets_at ? "  reset " + fmt.clock(fuel.resets_at) : "";
        el.appendChild(line("FUEL", bar(left) + " " + Math.round(left * 100) + "% " + fuel.name + resets,
          usage.near_limit ? "term-hot" : ""));
      } else if (fuel && fmt.unread(usage, fuel.name)) {
        el.appendChild(line("FUEL", "no reading  " + fuel.name));
      } else if (fuel) {
        el.appendChild(line("FUEL", "[" + "?".repeat(WIDTH) + "] " + fmt.tokens(fuel.tokens_used) + " tok " + fuel.name + "  no limit set"));
      }
      const speed = line("SPEED", fmt.tokens(usage.burn_rate_per_hour) + "/h  peak " + fmt.tokens(usage.peak_rate_per_hour) + "/h  ");
      const ticker = fmt.el("span", "ticker");
      const windows = usage.windows.map(function (w) { return w.name + ":" + fmt.tokens(w.tokens_used); }).join("  ");
      ticker.appendChild(fmt.el("span", "", ">> " + windows + "  30d:" + fmt.tokens(usage.tokens_month) + " <<"));
      speed.appendChild(ticker);
      el.appendChild(speed);
      el.appendChild(line("ODO", String(usage.tokens_month).padStart(11, "0")));
      if (!usage.available) {
        el.appendChild(line("!!", "OFFLINE: CLI missing or logged out", "term-hot term-blink"));
      } else if (usage.near_limit) {
        el.appendChild(line("!!", "QUOTA CRITICAL", "term-hot term-blink"));
      }
      el.title = usage.note || "";
    },
  });
})();
