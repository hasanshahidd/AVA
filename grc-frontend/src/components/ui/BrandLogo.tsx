'use client';

/**
 * A product's mark in a fixed square tile: the vendored brand logo (brandLogos.ts) → the program's own icon read by
 * a scan (iconSrc, an inline PNG data URL only) → for an unbranded AI entry its category glyph → the register's grey
 * lettermark. The tile never changes size, so a logo that loads or fails never moves the row. Logos sit on a white
 * tile with a hairline ring, so black marks stay readable on any page background.
 */
import { useEffect, useState, useSyncExternalStore } from 'react';
import { Cpu, FileBox, Package, Plug, Puzzle, type LucideIcon } from 'lucide-react';
import { SI_DIR, brandLogoFile, genericAiIcon, lettermark, publisherLogoFile, safeIconSrc, siLogoFile, type BrandKind, type GenericIcon } from './brandLogos';

const GLYPH: Record<GenericIcon, LucideIcon> = { gpu: Cpu, models: FileBox, extension: Puzzle, library: Package, api: Plug };
/** The register rows' letter tile (assets/_workspace: 26 px, radius 7, 12 px semibold), scaled for other sizes. */
const GREY_BG = '#EEF1F3';
const GREY_INK = '#78838F';
const SCANNED_PX = 32;   // scans extract program icons at 32 x 32

export type BrandLogoProps = {
  kind: BrandKind;
  /** catalogue / library key, OS family or name, cloud provider, or model name (see brandLogos.ts) */
  id?: string | null;
  /** the product's display name: the lettermark and the default label */
  name: string;
  /** tile edge in CSS px; 26 matches the register rows */
  size?: number;
  /** the program's own icon from a scan: used only when it is a `data:image/png;base64,` URL */
  iconSrc?: string | null;
  /** software: its publisher, matched when the name is not */
  publisher?: string | null;
  /** the AI catalogue category, so an unbranded library or model file gets its category glyph */
  category?: string | null;
  /** accessible name (default: "<name> logo") */
  label?: string;
  /** the name is printed right next to it: hide the tile from screen readers */
  decorative?: boolean;
  className?: string;
};

// one fetch of the Simple Icons index (~100 KB) per page load, only once a software tile has no other mark
type SiIndex = Record<string, string>;
let siLoaded: SiIndex | null = null;
let siLoading: Promise<SiIndex> | null = null;
const loadSi = () => (siLoading ??= fetch(`${SI_DIR}index.json`).then((r) => (r.ok ? r.json() : {})).catch(() => ({}))
  .then((m: SiIndex) => (siLoaded = m)));
function useSiIndex(wanted: boolean): SiIndex | null {
  const [index, setIndex] = useState<SiIndex | null>(siLoaded);
  useEffect(() => {
    if (!wanted || index) return;
    let live = true;
    loadSi().then((m) => { if (live) setIndex(m); });
    return () => { live = false; };
  }, [wanted, index]);
  return index;
}

const noop = () => () => {};
const useDpr = () => useSyncExternalStore(noop, () => window.devicePixelRatio || 1, () => 1);

export function BrandLogo({ kind, id, name, size = 26, iconSrc, publisher, category, label, decorative = false, className = '' }: BrandLogoProps) {
  const [failed, setFailed] = useState<string[]>([]);
  const dpr = useDpr();
  const logo = brandLogoFile(kind, id, name);
  const scanned = safeIconSrc(iconSrc);
  // software no rule names and no scan drew: its publisher's mark, then Simple Icons by name / publisher
  const bare = kind === 'software' && !logo && !scanned;
  const pubLogo = bare ? publisherLogoFile(publisher) : null;
  const si = useSiIndex(bare && !pubLogo);
  const siLogo = bare && !pubLogo ? siLogoFile(si, name, publisher) : null;
  const src = [logo, scanned, pubLogo, siLogo].find((s): s is string => !!s && !failed.includes(s)) ?? null;
  const glyph = !src && kind === 'ai' ? genericAiIcon(id, category) : null;
  const radius = Math.round((size * 7) / 26);
  const a11y = decorative ? { 'aria-hidden': true as const } : { role: 'img', 'aria-label': label ?? `${name} logo` };
  const box = { width: size, height: size, borderRadius: radius, flex: 'none' as const, display: 'inline-grid', placeItems: 'center', overflow: 'hidden' };

  if (src) {
    const isScanned = src === scanned;
    // a vendored mark gets breathing room inside its ring; a program icon already has its own shape and fills the tile
    const inner = isScanned ? size : size <= 18 ? size - 4 : Math.round(size * 0.68);
    // nearest-neighbour only when the 32 px source maps to whole device pixels (1x, 2x ...); smooth otherwise
    const crisp = isScanned && Number.isInteger((size * dpr) / SCANNED_PX);
    return (
      <span {...a11y} data-brand-logo={isScanned ? 'scanned' : 'vendored'} className={className}
        style={{ ...box, background: isScanned ? 'transparent' : '#FFFFFF', boxShadow: isScanned ? undefined : 'inset 0 0 0 1px #E8ECEE' }}>
        {/* eslint-disable-next-line @next/next/no-img-element -- same-origin SVG or inline PNG; next/image adds nothing here */}
        <img src={src} alt="" width={inner} height={inner} draggable={false} decoding="async"
          style={{ width: inner, height: inner, objectFit: 'contain', imageRendering: crisp ? 'pixelated' : 'auto' }}
          onError={() => setFailed((f) => [...f, src])} />
      </span>
    );
  }
  const Glyph = glyph ? GLYPH[glyph] : null;
  return (
    <span {...a11y} data-brand-logo={Glyph ? 'glyph' : 'lettermark'} className={className}
      style={{ ...box, background: GREY_BG, color: GREY_INK, fontSize: Math.round((size * 12) / 26), fontWeight: 600, lineHeight: 1 }}>
      {Glyph ? <Glyph size={Math.round(size * 0.58)} strokeWidth={1.75} aria-hidden /> : lettermark(name)}
    </span>
  );
}

export default BrandLogo;
