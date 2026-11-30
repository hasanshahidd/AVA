"use client";

// Ribbon "Layout", "Review" and "View" tabs. Layout margins/width and every View
// setting change only the editing area (they are not saved with the text);
// text direction is saved on the selected paragraphs.
import { useEffect, useState } from "react";
import type { Editor } from "@tiptap/react";
import {
  ChevronUp, Columns3, Maximize2, Minimize2, PilcrowLeft, PilcrowRight, Ruler, SpellCheck, Volume2, VolumeX, WrapText,
  ZoomIn, ZoomOut, FileText, Pilcrow,
} from "lucide-react";
import { BIG, ICON, BigBtn, Dropdown, MenuItem, RBtn, RGroup, Row, Rows } from "./RibbonParts";
import { htmlToText } from "./content";

export type Margins = "normal" | "narrow" | "moderate" | "wide";
export type PageWidth = "full" | "page" | "narrow";
export type ViewState = {
  zoom: number; fullscreen: boolean; collapsed: boolean; showMarks: boolean;
  margins: Margins; width: PageWidth; spellcheck: boolean;
};
export const MARGINS: Record<Margins, { label: string; hint: string; pad: string }> = {
  normal: { label: "Normal", hint: "Comfortable space around the text", pad: "20px 28px" },
  narrow: { label: "Narrow", hint: "Most room for text", pad: "8px 12px" },
  moderate: { label: "Moderate", hint: "A little more room", pad: "14px 20px" },
  wide: { label: "Wide", hint: "Generous margins", pad: "28px 56px" },
};
export const WIDTHS: Record<PageWidth, { label: string; hint: string; max: string }> = {
  full: { label: "Full width", hint: "Text fills the field", max: "none" },
  page: { label: "Page", hint: "Letter/A4 page width, centred", max: "816px" },
  narrow: { label: "Narrow column", hint: "Easy-to-read 600px column", max: "600px" },
};
const ZOOMS = [50, 75, 90, 100, 110, 125, 150, 175, 200];

type SetView = (patch: Partial<ViewState>) => void;

export function LayoutTab({ editor, view, setView }: { editor: Editor; view: ViewState; setView: SetView }) {
  const dir = (editor.getAttributes("paragraph").dir || editor.getAttributes("heading").dir) as string | null;
  return (
    <>
      <RGroup label="Page Setup">
        <Dropdown big label="Margins" trigger={<><Ruler size={BIG} /><span>Margins</span></>}>
          {(close) => (Object.keys(MARGINS) as Margins[]).map((k) => (
            <MenuItem key={k} active={view.margins === k} onClick={() => { setView({ margins: k }); close(); }}>
              <span className="w-20 font-medium">{MARGINS[k].label}</span><span className="text-[11px] text-slate-500">{MARGINS[k].hint}</span>
            </MenuItem>
          ))}
        </Dropdown>
        <Dropdown big label="Width" trigger={<><Columns3 size={BIG} /><span>Width</span></>}>
          {(close) => (Object.keys(WIDTHS) as PageWidth[]).map((k) => (
            <MenuItem key={k} active={view.width === k} onClick={() => { setView({ width: k }); close(); }}>
              <span className="w-28 font-medium">{WIDTHS[k].label}</span><span className="text-[11px] text-slate-500">{WIDTHS[k].hint}</span>
            </MenuItem>
          ))}
        </Dropdown>
        <Dropdown big label="Text Direction" trigger={<><WrapText size={BIG} /><span>Text Direction</span></>}>
          {(close) => (<>
            <MenuItem active={dir !== "rtl"} onClick={() => { editor.chain().focus().setBlockAttrs({ dir: null }).run(); close(); }}>
              <PilcrowRight size={ICON} /> Left-to-right
            </MenuItem>
            <MenuItem active={dir === "rtl"} onClick={() => { editor.chain().focus().setBlockAttrs({ dir: "rtl" }).run(); close(); }}>
              <PilcrowLeft size={ICON} /> Right-to-left (Arabic, Urdu, Hebrew)
            </MenuItem>
          </>)}
        </Dropdown>
      </RGroup>
    </>
  );
}

export function countsOf(editor: Editor) {
  const text = editor.state.doc.textBetween(0, editor.state.doc.content.size, "\n", " ");
  let paragraphs = 0;
  editor.state.doc.descendants((n) => { if (n.isTextblock && n.textContent.trim()) paragraphs += 1; return true; });
  return {
    words: editor.storage.characterCount?.words?.() ?? (text.match(/\S+/g) || []).length,
    chars: editor.storage.characterCount?.characters?.() ?? text.length,
    charsNoSpaces: text.replace(/\s/g, "").length,
    paragraphs,
  };
}

export function ReviewTab({ editor, view, setView }: { editor: Editor; view: ViewState; setView: SetView }) {
  const [speaking, setSpeaking] = useState(false);
  const canSpeak = typeof window !== "undefined" && "speechSynthesis" in window;
  useEffect(() => () => { if (canSpeak) window.speechSynthesis.cancel(); }, [canSpeak]);
  const readAloud = () => {
    if (!canSpeak) return;
    if (speaking) { window.speechSynthesis.cancel(); setSpeaking(false); return; }
    const { from, to, empty } = editor.state.selection;
    const text = empty ? htmlToText(editor.getHTML()) : editor.state.doc.textBetween(from, to, " ");
    if (!text.trim()) return;
    const u = new SpeechSynthesisUtterance(text);
    u.onend = () => setSpeaking(false);
    u.onerror = () => setSpeaking(false);
    window.speechSynthesis.speak(u);
    setSpeaking(true);
  };
  const c = countsOf(editor);
  return (
    <>
      <RGroup label="Proofing">
        <BigBtn label="Spelling" icon={<SpellCheck size={BIG} />} active={view.spellcheck}
          onClick={() => setView({ spellcheck: !view.spellcheck })} />
        <Dropdown big caret={false} label="Word Count" trigger={<><FileText size={BIG} /><span>Word Count</span></>}>
          {() => (
            <table className="m-1 text-[12px]"><tbody>
              {[["Words", c.words], ["Characters (no spaces)", c.charsNoSpaces], ["Characters (with spaces)", c.chars], ["Paragraphs", c.paragraphs]].map(([k, v]) => (
                <tr key={String(k)}><td className="py-0.5 pr-6 text-slate-600">{k}</td><td className="text-right font-medium tabular-nums">{v}</td></tr>
              ))}
            </tbody></table>
          )}
        </Dropdown>
      </RGroup>
      {canSpeak && (
        <RGroup label="Speech">
          <BigBtn label={speaking ? "Stop" : "Read Aloud"} icon={speaking ? <VolumeX size={BIG} /> : <Volume2 size={BIG} />} active={speaking} onClick={readAloud} />
        </RGroup>
      )}
    </>
  );
}

export function ViewTab({ view, setView }: { view: ViewState; setView: SetView }) {
  const step = (d: 1 | -1) => {
    const i = ZOOMS.indexOf(view.zoom);
    const next = ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, (i < 0 ? ZOOMS.indexOf(100) : i) + d))];
    setView({ zoom: next });
  };
  return (
    <>
      <RGroup label="Immersive">
        <BigBtn label={view.fullscreen ? "Exit Full Screen" : "Full Screen"} icon={view.fullscreen ? <Minimize2 size={BIG} /> : <Maximize2 size={BIG} />}
          active={view.fullscreen} onClick={() => setView({ fullscreen: !view.fullscreen })} />
      </RGroup>
      <RGroup label="Zoom">
        <Dropdown big label="Zoom" trigger={<><ZoomIn size={BIG} /><span>{view.zoom}%</span></>}>
          {(close) => ZOOMS.map((z) => (
            <MenuItem key={z} active={view.zoom === z} onClick={() => { setView({ zoom: z }); close(); }}>{z}%</MenuItem>
          ))}
        </Dropdown>
        <Rows>
          <RBtn label="Zoom In" onClick={() => step(1)}><ZoomIn size={ICON} /></RBtn>
          <RBtn label="Zoom Out" onClick={() => step(-1)}><ZoomOut size={ICON} /></RBtn>
        </Rows>
        <RBtn wide label="Zoom to 100%" onClick={() => setView({ zoom: 100 })}>100%</RBtn>
      </RGroup>
      <RGroup label="Show">
        <Rows>
          <Row>
            <RBtn wide label="Show paragraph marks" active={view.showMarks} onClick={() => setView({ showMarks: !view.showMarks })}><Pilcrow size={ICON} /> Formatting marks</RBtn>
          </Row>
          <Row>
            <RBtn wide label="Collapse the Ribbon (click a tab to open it again)" onClick={() => setView({ collapsed: true })}><ChevronUp size={ICON} /> Collapse ribbon</RBtn>
          </Row>
        </Rows>
      </RGroup>
    </>
  );
}
