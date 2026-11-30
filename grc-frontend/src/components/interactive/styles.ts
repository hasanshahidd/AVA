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
.idr[data-variant="text"]{border-radius:4px;text-decoration:underline dotted rgba(0,91,150,.5);text-decoration-thickness:1px;text-underline-offset:3px}
/* visible at rest and on hover (owner, 30 Nov): a row shows a tint + an arrow, a cell a ring + an arrow */
.idr[data-variant="row"]:not(tr),.idr[data-variant="cell"]{position:relative}
.idr[data-variant="row"]:not(tr):not([data-hit]):hover::after,.idr[data-variant="cell"]:not([data-hit]):hover::after{content:"→";position:absolute;right:4px;top:50%;transform:translateY(-50%);font-size:11px;font-weight:700;color:#005B96;pointer-events:none;background:rgba(255,255,255,.85);border-radius:4px;padding:0 2px}
.idr[data-variant="cell"]:hover{background:rgba(0,91,150,.05)}
tr.idr:hover>td:last-child{box-shadow:inset -3px 0 0 #005B96}
.idr[data-variant="text"]:hover,.idr[data-variant="text"][data-peek]{color:#005B96;text-decoration:underline;text-underline-offset:2px}
.idr[data-selected]{background:rgba(0,91,150,.10)}
.idr[data-variant="cell"][data-selected],.idr[data-variant="mark"][data-selected]{box-shadow:inset 0 0 0 2px #005B96}
.idr[data-dimmed]{opacity:.42}
.idr[data-dimmed]:hover{opacity:.8}
.idr-more{opacity:0;transition:opacity .12s}
.idr:hover>.idr-more,.idr:focus-visible>.idr-more,.idr-more:focus-visible{opacity:1}
[data-tile-focus]{position:fixed!important;inset:28px!important;z-index:70!important;max-width:none!important;max-height:none!important;box-shadow:0 30px 80px -20px rgba(15,23,42,.45)!important}
@media (prefers-reduced-motion:reduce){.idr{transition:none}}
/* ---- structure (owner, 29 Nov): strong table header band, boxed cards with a header band, blurred drawer backdrop.
   Tints of the product palette only (#005B96 on white); no new colours. ---- */
.idr-backdrop{background:rgba(15,23,42,.22);-webkit-backdrop-filter:blur(1.5px);backdrop-filter:blur(1.5px);animation:idr-fade .15s ease-out}
@keyframes idr-fade{from{opacity:0}to{opacity:1}}
.cw-dashboard main thead th:not([style*="transparent"]),[data-drill-drawer] thead th,.ix-thead{background:#E3ECF4!important;color:#0F2A43!important;font-weight:700!important;border-bottom:1px solid #B9CCDD!important}
:where(.cw-dashboard main thead th:not([style*="transparent"])){position:sticky;top:0;z-index:1}
.cw-dashboard main thead th button,[data-drill-drawer] thead th button{color:inherit;font-weight:inherit}
/* a long name in the drawer wraps to two lines (full text on hover) instead of ending in an ellipsis */
[data-drill-drawer] td .truncate{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
/* card header band: put on the header row of a card. --ix-pad = the padding of the card (default 18px). */
.ix-head{margin:calc(var(--ix-pad,18px)*-1) calc(var(--ix-pad,18px)*-1) 12px;padding:10px var(--ix-pad,18px) 9px;background:#F3F7FA;border-bottom:1px solid #DCE5EE;border-radius:var(--ix-r,13px) var(--ix-r,13px) 0 0}
.ix-head h2,.ix-head h3,.ix-title{font-weight:700!important;color:#0F172A}
.ix-box{border:1px solid #E2E5EC;border-radius:10px;background:#FBFCFD;padding:10px 12px}
.ix-label{margin:0;font-size:10.5px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#334155}
/* whole-box click: .ix-hit on a card / row / bar group makes every pixel of it open the drill marked data-hit
   (its headline number), so bars, chips, labels and sparklines are never dead. Other controls inside stay on top. */
.ix-hit{position:relative;cursor:pointer}
.ix-hit [data-hit]::after{content:"";position:absolute;inset:0;border-radius:inherit}
.ix-hit:has([data-hit]:hover){box-shadow:inset 0 0 0 1.5px rgba(0,91,150,.45)}
.ix-hit:has([data-hit]:focus-visible){outline:2px solid #005B96;outline-offset:1px}
.ix-hit :where([data-drill],a,button):not([data-hit]):not([data-cover]):not(.absolute){position:relative;z-index:1}
.ix-hit :where(a,button,[data-tile-menu]).absolute{z-index:2}
.ix-hit>[data-cover]{position:absolute;inset:0;z-index:0;border-radius:inherit}
.ix-num{font-weight:700;font-variant-numeric:tabular-nums;color:#0F172A}
`;
