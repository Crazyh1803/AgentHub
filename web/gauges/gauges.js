/* Draws the usage gauges (ARCHITECTURE.md, "Usage gauges").
 *
 * A gauge style is a small file in web/gauges/ that registers itself:
 *   HubGauges.register("dial", { render(el, usage, theme) { ... } });
 * The theme picks the style with one CSS variable, --gauge-style, so themes
 * stay variables-only. Unknown or missing style: the server's plain meters
 * stay as they are. Styles draw only with the theme's CSS variables.
 *
 * `usage` is one agent's usage.json plus `available` (the health check).
 * `theme` is { name, style }.
 */
(function () {
  const styles = {};

  function themeInfo() {
    const css = getComputedStyle(document.documentElement);
    const link = document.getElementById("theme");
    const name = link ? link.getAttribute("href").split("/").pop().split(".css")[0] : "";
    return { name: name, style: css.getPropertyValue("--gauge-style").trim() };
  }

  function draw() {
    const panel = document.getElementById("usage");
    const dataTag = panel && panel.querySelector(".usage-data");
    if (!dataTag) return;
    const theme = themeInfo();
    const style = styles[theme.style];
    if (!style) return;
    const data = JSON.parse(dataTag.textContent);
    panel.querySelectorAll(".usage-agent").forEach(function (el) {
      const usage = data[el.dataset.agent];
      if (!usage) return;
      el.className = "usage-agent gauges gauges-" + theme.style;
      // "No reading since ..." and its Refresh (RV10) are the server's, in every style.
      const unread = el.querySelector(".usage-unread");
      el.replaceChildren();
      style.render(el, usage, theme);
      if (unread) el.appendChild(unread);
    });
  }

  // Helpers the styles share.
  const fmt = {
    tokens: function (n) {
      if (n === null || n === undefined) return "?";
      if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
      if (n >= 1e3) return Math.round(n / 1e3) + "k";
      return String(n);
    },
    clock: function (iso) {
      if (!iso) return "";
      const d = new Date(iso);
      const sameDay = d.toDateString() === new Date().toDateString();
      const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      return sameDay ? time : d.toLocaleDateString([], { weekday: "short" }) + " " + time;
    },
    // The window the fuel gauge shows: the fullest one with a known percent,
    // else the 5-hour one (tokens only).
    fuelWindow: function (usage) {
      const known = usage.windows.filter(function (w) { return w.pct_used !== null; });
      if (known.length) return known.reduce(function (a, b) { return b.pct_used > a.pct_used ? b : a; });
      return usage.windows[0] || null;
    },
    // No percent because there is no current reading (RV10), not for want of a limit.
    unread: function (usage, name) { return (usage.unread || []).includes(name); },
    warning: function (usage) {
      if (!usage.available) return "unavailable";
      if (usage.near_limit) return "near its limit";
      return "";
    },
    el: function (tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    },
  };

  window.HubGauges = {
    register: function (name, style) { styles[name] = style; draw(); },
    fmt: fmt,
    draw: draw,
  };

  // The usage strip is swapped in by htmx on load and every minute.
  document.addEventListener("htmx:afterSettle", draw);
  // The theme picker swaps the stylesheet; redraw once the new one is in.
  document.addEventListener("DOMContentLoaded", function () {
    const link = document.getElementById("theme");
    if (link) link.addEventListener("load", draw);
  });
})();
