"use client";

// Ribbon "Home" tab: Clipboard, Font, Paragraph, Styles, Editing.
import type { Editor } from "@tiptap/react";
import type { Mark } from "@tiptap/pm/model";
import {
  AlignCenter, AlignJustify, AlignLeft, AlignRight, AArrowDown, AArrowUp, ArrowDownAZ, ArrowUpDown, Baseline,
  Bold, CaseSensitive, ClipboardPaste, Copy, Highlighter, IndentDecrease, IndentIncrease, Italic, List, ListOrdered,
  ListTree, PaintBucket, Paintbrush, Pilcrow, RemoveFormatting, Replace, Scissors, Search, SquareDashedBottom,
  Strikethrough, Subscript, Superscript, TextSelect, Underline,
} from "lucide-react";
import { sanitizeHtml } from "@/app/(dashboard)/helpdesk/_sanitize";
import { BIG, ICON, BigBtn, ColorGrid, Dropdown, FONT_COLORS, HIGHLIGHTS, MenuItem, RBtn, RGroup, Row, Rows, SHADES } from "./RibbonParts";
import { CASE_LABELS, FONT_SIZES, captureMarks, changeCase, currentPt, multilevelList, sortSelection, stepSize, type CaseMode } from "./commands";
import { textToHtml } from "./content";

export const FONTS: { label: string; value: string }[] = [
  { label: "Arial", value: "Arial, Helvetica, sans-serif" },
  { label: "Calibri", value: "Calibri, Carlito, sans-serif" },
  { label: "Cambria", value: "Cambria, Georgia, serif" },
  { label: "Courier New", value: "'Courier New', Courier, monospace" },
  { label: "Georgia", value: "Georgia, serif" },
  { label: "Segoe UI", value: "'Segoe UI', Roboto, sans-serif" },
  { label: "Tahoma", value: "Tahoma, Verdana, sans-serif" },
  { label: "Times New Roman", value: "'Times New Roman', Times, serif" },
  { label: "Trebuchet MS", value: "'Trebuchet MS', sans-serif" },
  { label: "Verdana", value: "Verdana, Geneva, sans-serif" },
];

const LINE_SPACING = ["1.0", "1.15", "1.5", "2.0", "2.5", "3.0"];
const BORDER_OPTS: [string | null, string][] = [
  ["bottom", "Bottom Border"], ["top", "Top Border"], ["left", "Left Border"], ["right", "Right Border"],
  ["box", "Outside Borders"], [null, "No Border"],
];
const STYLES: { key: string; label: string; preview: string; apply: (e: Editor) => void; active: (e: Editor) => boolean }[] = [
  { key: "normal", label: "Normal", preview: "text-[13px]",
    apply: (e) => e.chain().focus().setParagraph().setBlockAttrs({ blockStyle: null }).run(),
    active: (e) => e.isActive("paragraph", { blockStyle: null }) },
  { key: "nospacing", label: "No Spacing", preview: "text-[13px]",
    apply: (e) => e.chain().focus().setParagraph().setBlockAttrs({ blockStyle: "nospacing" }).run(),
    active: (e) => e.isActive("paragraph", { blockStyle: "nospacing" }) },
  { key: "h1", label: "Heading 1", preview: "text-[15px] text-[#2f5496]",
    apply: (e) => e.chain().focus().setHeading({ level: 1 }).setBlockAttrs({ blockStyle: null }).run(),
    active: (e) => e.isActive("heading", { level: 1 }) },
  { key: "h2", label: "Heading 2", preview: "text-[14px] text-[#2f5496]",
    apply: (e) => e.chain().focus().setHeading({ level: 2 }).setBlockAttrs({ blockStyle: null }).run(),
    active: (e) => e.isActive("heading", { level: 2 }) },
  { key: "title", label: "Title", preview: "text-[17px]",
    apply: (e) => e.chain().focus().setParagraph().setBlockAttrs({ blockStyle: "title" }).run(),
    active: (e) => e.isActive("paragraph", { blockStyle: "title" }) },
  { key: "subtitle", label: "Subtitle", preview: "text-[13px] text-[#5a5a5a]",
    apply: (e) => e.chain().focus().setParagraph().setBlockAttrs({ blockStyle: "subtitle" }).run(),
    active: (e) => e.isActive("paragraph", { blockStyle: "subtitle" }) },
];

function indent(editor: Editor, dir: 1 | -1) {
  const item = editor.isActive("taskItem") ? "taskItem" : "listItem";
  if (editor.isActive("bulletList") || editor.isActive("orderedList") || editor.isActive("taskList")) {
    editor.chain().focus()[dir > 0 ? "sinkListItem" : "liftListItem"](item).run();
    return;
  }
  const cur = Number(editor.getAttributes("paragraph").indent || editor.getAttributes("heading").indent || 0);
  editor.chain().focus().setBlockAttrs({ indent: Math.max(0, Math.min(8, cur + dir)) }).run();
}

export function HomeTab({ editor, painter, setPainter, showMarks, setShowMarks, openFind, notify }: {
  editor: Editor;
  painter: readonly Mark[] | null;
  setPainter: (m: readonly Mark[] | null) => void;
  showMarks: boolean;
  setShowMarks: (v: boolean) => void;
  openFind: (mode: "find" | "replace") => void;
  notify: (msg: string) => void;
}) {
  const clip = (cmd: "cut" | "copy") => {
    editor.view.focus();
    let ok = false;
    try { ok = document.execCommand(cmd); } catch { ok = false; }
    if (!ok) notify(`Your browser blocked ${cmd}. Use Ctrl+${cmd === "cut" ? "X" : "C"} instead.`);
  };
  const paste = async () => {
    try {
      const items = await navigator.clipboard.read();
      for (const it of items) {
        if (it.types.includes("text/html")) {
          const html = await (await it.getType("text/html")).text();
          editor.chain().focus().insertContent(sanitizeHtml(html)).run();
          return;
        }
      }
      const text = await navigator.clipboard.readText();
      if (text) editor.chain().focus().insertContent(textToHtml(text)).run();
    } catch {
      notify("Your browser doesn't let the Paste button read the clipboard. Press Ctrl+V to paste.");
    }
  };
  const fontValue = (editor.getAttributes("textStyle").fontFamily as string) || "";
  const pt = currentPt(editor);
  const sizes = FONT_SIZES.includes(pt) ? FONT_SIZES : [...FONT_SIZES, pt].sort((a, b) => a - b);
  const lastColor = (editor.getAttributes("textStyle").color as string) || "#c00000";
  const lastHi = (editor.getAttributes("highlight").color as string) || "#ffff00";
  const curLh = (editor.getAttributes("paragraph").lineHeight as string) || "";
  const align = (a: "left" | "center" | "right" | "justify") => editor.isActive({ textAlign: a });

  return (
    <>
      <RGroup label="Clipboard">
        <BigBtn label="Paste" icon={<ClipboardPaste size={BIG} />} onClick={paste} />
        <Rows>
          <RBtn label="Cut (Ctrl+X)" onClick={() => clip("cut")} disabled={editor.state.selection.empty}><Scissors size={ICON} /></RBtn>
          <RBtn label="Copy (Ctrl+C)" onClick={() => clip("copy")} disabled={editor.state.selection.empty}><Copy size={ICON} /></RBtn>
          <RBtn label={painter ? "Format Painter is on: select text to apply (click to cancel)" : "Format Painter: copy formatting from the selection, then select text to apply it"}
            active={!!painter} onClick={() => setPainter(painter ? null : captureMarks(editor))}><Paintbrush size={ICON} /></RBtn>
        </Rows>
      </RGroup>

      <RGroup label="Font">
        <Rows>
          <Row>
            <select aria-label="Font" title="Font" value={FONTS.find((f) => f.value === fontValue)?.value ?? fontValue}
              onChange={(e) => (e.target.value ? editor.chain().focus().setFontFamily(e.target.value).run() : editor.chain().focus().unsetFontFamily().run())}
              className="h-7 w-[132px] rounded-[3px] border border-[#c8ced8] bg-white px-1 text-[12px]">
              <option value="">Default font</option>
              {FONTS.map((f) => <option key={f.label} value={f.value} style={{ fontFamily: f.value }}>{f.label}</option>)}
              {fontValue && !FONTS.some((f) => f.value === fontValue) && <option value={fontValue}>{fontValue.split(",")[0].replace(/'/g, "")}</option>}
            </select>
            <select aria-label="Font size" title="Font size" value={String(pt)}
              onChange={(e) => editor.chain().focus().setFontSize(`${e.target.value}pt`).run()}
              className="h-7 w-[52px] rounded-[3px] border border-[#c8ced8] bg-white px-1 text-[12px]">
              {sizes.map((s) => <option key={s} value={String(s)}>{s}</option>)}
            </select>
            <RBtn label="Increase Font Size" onClick={() => stepSize(editor, 1)}><AArrowUp size={ICON} /></RBtn>
            <RBtn label="Decrease Font Size" onClick={() => stepSize(editor, -1)}><AArrowDown size={ICON} /></RBtn>
            <Dropdown label="Change Case" trigger={<CaseSensitive size={ICON} />}>
              {(close) => (Object.keys(CASE_LABELS) as CaseMode[]).map((m) => (
                <MenuItem key={m} onClick={() => { changeCase(editor, m); close(); }}>{CASE_LABELS[m]}</MenuItem>
              ))}
            </Dropdown>
            <RBtn label="Clear All Formatting" onClick={() => editor.chain().focus().unsetAllMarks().setBlockAttrs({ lineHeight: null, shading: null, border: null, blockStyle: null, indent: 0 }).unsetTextAlign().run()}>
              <RemoveFormatting size={ICON} />
            </RBtn>
          </Row>
          <Row>
            <RBtn label="Bold (Ctrl+B)" active={editor.isActive("bold")} onClick={() => editor.chain().focus().toggleBold().run()}><Bold size={ICON} /></RBtn>
            <RBtn label="Italic (Ctrl+I)" active={editor.isActive("italic")} onClick={() => editor.chain().focus().toggleItalic().run()}><Italic size={ICON} /></RBtn>
            <RBtn label="Underline (Ctrl+U)" active={editor.isActive("underline")} onClick={() => editor.chain().focus().toggleUnderline().run()}><Underline size={ICON} /></RBtn>
            <RBtn label="Strikethrough" active={editor.isActive("strike")} onClick={() => editor.chain().focus().toggleStrike().run()}><Strikethrough size={ICON} /></RBtn>
            <RBtn label="Subscript" active={editor.isActive("subscript")} onClick={() => editor.chain().focus().unsetSuperscript().toggleSubscript().run()}><Subscript size={ICON} /></RBtn>
            <RBtn label="Superscript" active={editor.isActive("superscript")} onClick={() => editor.chain().focus().unsetSubscript().toggleSuperscript().run()}><Superscript size={ICON} /></RBtn>
            <span className="mx-0.5 h-5 w-px bg-[#d5dae2]" />
            <RBtn label={`Text Highlight Color (${lastHi})`} onClick={() => editor.chain().focus().toggleHighlight({ color: lastHi }).run()} active={editor.isActive("highlight")}>
              <span className="flex flex-col items-center"><Highlighter size={13} /><span className="mt-[1px] h-[3px] w-4" style={{ background: lastHi }} /></span>
            </RBtn>
            <Dropdown label="Highlight colours" trigger={null}>
              {(close) => <ColorGrid colors={HIGHLIGHTS} cols={5} noneLabel="No Color"
                onNone={() => { editor.chain().focus().unsetHighlight().run(); close(); }}
                onPick={(c) => { editor.chain().focus().setHighlight({ color: c }).run(); close(); }} />}
            </Dropdown>
            <RBtn label={`Font Color (${lastColor})`} onClick={() => editor.chain().focus().setColor(lastColor).run()}>
              <span className="flex flex-col items-center"><Baseline size={13} /><span className="mt-[1px] h-[3px] w-4" style={{ background: lastColor }} /></span>
            </RBtn>
            <Dropdown label="Font colours" trigger={null}>
              {(close) => <ColorGrid colors={FONT_COLORS} noneLabel="Automatic"
                onNone={() => { editor.chain().focus().unsetColor().run(); close(); }}
                onPick={(c) => { editor.chain().focus().setColor(c).run(); close(); }} />}
            </Dropdown>
          </Row>
        </Rows>
      </RGroup>

      <RGroup label="Paragraph">
        <Rows>
          <Row>
            <RBtn label="Bullets" active={editor.isActive("bulletList")} onClick={() => editor.chain().focus().toggleBulletList().run()}><List size={ICON} /></RBtn>
            <RBtn label="Numbering" active={editor.isActive("orderedList")} onClick={() => editor.chain().focus().toggleOrderedList().run()}><ListOrdered size={ICON} /></RBtn>
            <RBtn label="Multilevel List (1, a, i by level; Tab / Shift+Tab to change level)" onClick={() => multilevelList(editor)}><ListTree size={ICON} /></RBtn>
            <RBtn label="Decrease Indent" onClick={() => indent(editor, -1)}><IndentDecrease size={ICON} /></RBtn>
            <RBtn label="Increase Indent" onClick={() => indent(editor, 1)}><IndentIncrease size={ICON} /></RBtn>
            <Dropdown label="Sort" trigger={<ArrowDownAZ size={ICON} />}>
              {(close) => (<>
                <MenuItem onClick={() => { if (!sortSelection(editor)) notify("Select two or more paragraphs or list items to sort."); close(); }}>Sort A → Z</MenuItem>
                <MenuItem onClick={() => { if (!sortSelection(editor, true)) notify("Select two or more paragraphs or list items to sort."); close(); }}>Sort Z → A</MenuItem>
              </>)}
            </Dropdown>
            <RBtn label="Show/Hide ¶ (paragraph marks)" active={showMarks} onClick={() => setShowMarks(!showMarks)}><Pilcrow size={ICON} /></RBtn>
          </Row>
          <Row>
            <RBtn label="Align Left" active={align("left")} onClick={() => editor.chain().focus().setTextAlign("left").run()}><AlignLeft size={ICON} /></RBtn>
            <RBtn label="Center" active={align("center")} onClick={() => editor.chain().focus().setTextAlign("center").run()}><AlignCenter size={ICON} /></RBtn>
            <RBtn label="Align Right" active={align("right")} onClick={() => editor.chain().focus().setTextAlign("right").run()}><AlignRight size={ICON} /></RBtn>
            <RBtn label="Justify" active={align("justify")} onClick={() => editor.chain().focus().setTextAlign("justify").run()}><AlignJustify size={ICON} /></RBtn>
            <Dropdown label="Line and Paragraph Spacing" trigger={<ArrowUpDown size={ICON} />}>
              {(close) => (<>
                {LINE_SPACING.map((v) => (
                  <MenuItem key={v} active={curLh === v} onClick={() => { editor.chain().focus().setBlockAttrs({ lineHeight: v === "1.0" ? "1" : v }).run(); close(); }}>{v}</MenuItem>
                ))}
                <MenuItem onClick={() => { editor.chain().focus().setBlockAttrs({ lineHeight: null }).run(); close(); }}>Reset to default</MenuItem>
              </>)}
            </Dropdown>
            <Dropdown label="Shading" trigger={<PaintBucket size={ICON} />}>
              {(close) => <ColorGrid colors={[...SHADES, ...FONT_COLORS.slice(10)]} noneLabel="No Color"
                onNone={() => { editor.chain().focus().setBlockAttrs({ shading: null }).run(); close(); }}
                onPick={(c) => { editor.chain().focus().setBlockAttrs({ shading: c }).run(); close(); }} />}
            </Dropdown>
            <Dropdown label="Borders" trigger={<SquareDashedBottom size={ICON} />}>
              {(close) => BORDER_OPTS.map(([k, l]) => (
                <MenuItem key={l} onClick={() => { editor.chain().focus().setBlockAttrs({ border: k }).run(); close(); }}>{l}</MenuItem>
              ))}
            </Dropdown>
          </Row>
        </Rows>
      </RGroup>

      <RGroup label="Styles">
        <div className="flex gap-1">
          {STYLES.map((s) => (
            <button key={s.key} type="button" title={s.label} onMouseDown={(e) => e.preventDefault()} onClick={() => s.apply(editor)}
              aria-pressed={s.active(editor)}
              className={`flex h-[54px] w-[66px] flex-col justify-between overflow-hidden rounded-[3px] border bg-white px-1.5 py-1 text-left ${s.active(editor) ? "border-[#2b7cd3] ring-1 ring-[#2b7cd3]" : "border-[#d5dae2] hover:border-[#9db7d6]"}`}>
              <span className={`truncate leading-tight ${s.preview}`}>AaBbCc</span>
              <span className="truncate text-[10px] text-slate-500">{s.label}</span>
            </button>
          ))}
        </div>
      </RGroup>

      <RGroup label="Editing">
        <Rows>
          <RBtn wide label="Find (Ctrl+F)" onClick={() => openFind("find")}><Search size={ICON} /> Find</RBtn>
          <RBtn wide label="Replace (Ctrl+H)" onClick={() => openFind("replace")}><Replace size={ICON} /> Replace</RBtn>
          <RBtn wide label="Select All (Ctrl+A)" onClick={() => editor.chain().focus().selectAll().run()}><TextSelect size={ICON} /> Select</RBtn>
        </Rows>
      </RGroup>
    </>
  );
}
