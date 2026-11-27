/** Shared look of the kit: font, and the CSS behind every <Drill> element (injected once by InteractiveRoot). */
export const FONT = "var(--font-poppins), 'Poppins', system-ui, sans-serif";

/**
 * .idr = an interactive datum. Variants: row (list rows), cell (grid cells, stats), mark (bar segments,
 * slices). States come from data attributes set by <Drill>: data-selected (in the page filter),
 * data-dimmed (its dimension is filtered to something else). Plain CSS so it also styles SVG marks and
 * survives CSS `zoom` wrappers.
 */
export const DRILL_CSS = `
.idr{cursor:pointer;-webkit-tap-highlight-color:transparent;transition:background-color .12s,opacity .12s,box-shadow .12s,filter .12s}
.idr:focus{outline:none}
.idr:focus-visible{outline:2px solid #005B96;outline-offset:1px}
.idr[data-variant="row"]{border-radius:6px;margin-inline:-6px;padding-inline:6px}
.idr[data-variant="row"]:hover,.idr[data-variant="row"][data-peek]{background:rgba(0,91,150,.07)}
.idr[data-variant="cell"]:hover,.idr[data-variant="cell"][data-peek]{box-shadow:inset 0 0 0 2px #005B96}
.idr[data-variant="mark"]:hover,.idr[data-variant="mark"][data-peek]{filter:brightness(1.12) saturate(1.1);box-shadow:0 0 0 2px #fff,0 0 0 4px rgba(0,91,150,.55)}
svg .idr[data-variant="mark"]:hover{filter:brightness(1.12);stroke:#0F172A;stroke-width:1.5}
.idr[data-variant="text"]{border-radius:4px}
.idr[data-variant="text"]:hover,.idr[data-variant="text"][data-peek]{color:#005B96;text-decoration:underline;text-underline-offset:2px}
.idr[data-selected]{background:rgba(0,91,150,.10)}
.idr[data-variant="cell"][data-selected],.idr[data-variant="mark"][data-selected]{box-shadow:inset 0 0 0 2px #005B96}
.idr[data-dimmed]{opacity:.42}
.idr[data-dimmed]:hover{opacity:.8}
.idr-more{opacity:0;transition:opacity .12s}
.idr:hover>.idr-more,.idr:focus-visible>.idr-more,.idr-more:focus-visible{opacity:1}
[data-tile-focus]{position:fixed!important;inset:28px!important;z-index:70!important;max-width:none!important;max-height:none!important;box-shadow:0 30px 80px -20px rgba(15,23,42,.45)!important}
@media (prefers-reduced-motion:reduce){.idr{transition:none}}
`;
