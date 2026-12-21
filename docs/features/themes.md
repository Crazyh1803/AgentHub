# Themes

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

A theme is one CSS file that sets variables only: `--bg`, `--panel`, `--text`, `--muted`, `--accent`, `--font-ui`, `--font-mono`, `--radius`. The UI uses those variables and nothing else for colour and type. Hackers = black background, neon green/cyan, monospace, scanline overlay; Comfy = warm neutrals, rounded corners, a sans-serif UI font.

*(added)* One optional variable, `--overlay`: a CSS background that
`base.css` draws over the whole page (it ignores clicks). Hackers uses it for
the scanlines, so the theme file still holds variables only. A theme
without it shows no overlay.

*(added, v0.2)* One more variable, `--gauge-style`, names the gauges that
draw the usage strip: a file in `web/gauges/` (`dial` for Comfy, `terminal`
for Hackers). A theme without it, or naming a style that does not exist,
keeps the plain meters.

*(added)* The projects sidebar (below) adds layout variables, all optional
with defaults in `base.css`, so a theme can restyle it from its own file:
`--page-max`, `--content-max`, `--sidebar-width`, `--sidebar-collapsed-width`,
`--sidebar-order` (-1 left, 1 right), `--sidebar-bg`, `--sidebar-text`,
`--sidebar-border`, `--sidebar-current-bg`, `--sidebar-current-mark`,
`--pin-on`, `--pin-off`, `--toggle-open`, `--toggle-closed` (glyphs, as CSS
strings), `--dot-running`, `--dot-failed`, `--dot-size`, `--dot-radius`,
`--group-open`, `--group-closed` (the project groups' arrows).
The list with comments is at the end of `base.css`.
