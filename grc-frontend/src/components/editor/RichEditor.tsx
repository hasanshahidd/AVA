"use client";

// RichEditor: a Word-style editor for every long-text Help Desk field.
//
//   <RichEditor value={html} onChange={setHtml} />
//
// - Ribbon tabs Home / Insert / Layout / Review / View (collapsible like Word).
// - Emits sanitized-on-render HTML ("" when empty, so `.trim()` required checks
//   keep working). Old plain-text / Markdown values load correctly (`legacy`).
// - Controlled: when the parent changes `value` (clear after send, insert a canned
//   reply) the content is re-seeded; typing never remounts the editor.
import { useEffect, useRef, useState } from "react";
import { EditorContent, useEditor, useEditorState } from "@tiptap/react";
import type { Mark } from "@tiptap/pm/model";
import type { EditorOptions } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import LinkExt from "@tiptap/extension-link";
import Underline from "@tiptap/extension-underline";
import TextStyle from "@tiptap/extension-text-style";
import Color from "@tiptap/extension-color";
import Highlight from "@tiptap/extension-highlight";
import FontFamily from "@tiptap/extension-font-family";
import TextAlign from "@tiptap/extension-text-align";
import Subscript from "@tiptap/extension-subscript";
import Superscript from "@tiptap/extension-superscript";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import Image from "@tiptap/extension-image";
import Placeholder from "@tiptap/extension-placeholder";
import CharacterCount from "@tiptap/extension-character-count";
import TaskList from "@tiptap/extension-task-list";
import TaskItem from "@tiptap/extension-task-item";
import { ChevronDown, ChevronUp, Redo2, Undo2 } from "lucide-react";
import { sanitizeHtml } from "@/app/(dashboard)/helpdesk/_sanitize";
import { useAiFillScope } from "@/app/(dashboard)/helpdesk/_ai_scope";
import { FontSize, ParagraphFormat, Search, searchKey } from "./extensions";
import { paintMarks } from "./commands";
import { toEditorHtml, type LegacyFormat } from "./content";
import { HomeTab } from "./HomeTab";
import { InsertTab, imageSrcFromFile } from "./InsertTab";
import { LayoutTab, MARGINS, ReviewTab, ViewTab, WIDTHS, countsOf, type ViewState } from "./OtherTabs";
import { FindBar } from "./FindBar";
import { ICON, RBtn } from "./RibbonParts";
import "./rich-content.css";

const TABS = ["Home", "Insert", "Layout", "Review", "View"] as const;
type Tab = (typeof TABS)[number];
const NOTICE_MS = 6000;

export type RichEditorProps = {
  value: string;
  onChange: (html: string) => void;
  placeholder?: string;
  /** How to read a stored value that isn't HTML yet: plain text (default) or Markdown (KB). */
  legacy?: LegacyFormat;
  /** Editing-area minimum height in px. */
  minHeight?: number;
  /** Upload a picture and return its URL (ticket / article attachment). Without it,
   *  pictures are embedded as small data URLs. */
  uploadImage?: (file: File) => Promise<string>;
  /** Text-character limit (not counting formatting). */
  maxChars?: number;
  ariaLabel?: string;
  autoFocus?: boolean;
  /** Start with the ribbon collapsed to its tab row (composers). */
  compact?: boolean;
  disabled?: boolean;
  /** Email templates: also accept {{ placeholder }} link targets. */
  placeholders?: boolean;
};

const PLACEHOLDER_URL = /^\{\{\s*[a-zA-Z0-9_.]+\s*\}\}$/;
// Clicks the editor handles itself; anything else must not trigger an enclosing
// <label> (Help Desk <Field> is a label, which would "click" the first ribbon button).
const OWN_CLICK = "button, input, select, textarea, a, label";

export function RichEditor({
  value, onChange, placeholder, legacy = "text", minHeight = 160, uploadImage, maxChars, ariaLabel,
  autoFocus, compact, disabled, placeholders,
}: RichEditorProps) {
  const inDialog = !!useAiFillScope()?.header; // every Help Desk Modal is an AI-fill scope with a header button
  const [tab, setTab] = useState<Tab>("Home");
  const [peek, setPeek] = useState(false);
  const [view, setViewState] = useState<ViewState>({
    zoom: 100, fullscreen: false, collapsed: compact ?? inDialog, showMarks: false, margins: "narrow", width: "full", spellcheck: true,
  });
  const setView = (p: Partial<ViewState>) => setViewState((v) => ({ ...v, ...p }));
  const [painter, setPainter] = useState<readonly Mark[] | null>(null);
  const [find, setFind] = useState<"find" | "replace" | null>(null);
  const [notice, setNotice] = useState("");
  const lastEmitted = useRef(value);
  const uploadRef = useRef(uploadImage);
  uploadRef.current = uploadImage;
  const notify = (m: string) => setNotice(m);

  const insertFiles = (files: File[], at?: number) => {
    const imgs = files.filter((f) => f.type.startsWith("image/"));
    if (!imgs.length) return false;
    imgs.forEach(async (f) => {
      try {
        const src = await imageSrcFromFile(f, uploadRef.current);
        const chain = editorRef.current?.chain().focus();
        if (!chain) return;
        (at != null ? chain.insertContentAt(at, { type: "image", attrs: { src, alt: f.name } }) : chain.setImage({ src, alt: f.name })).run();
      } catch (e: any) {
        notify(e?.message || "Couldn't add the picture.");
      }
    });
    return true;
  };

  // Built once: Tiptap compares options every render, so stable objects avoid needless re-configuration.
  const [extensions] = useState(() => [
    StarterKit,
    Underline,
    TextStyle,
    Color,
    FontFamily,
    FontSize,
    Highlight.configure({ multicolor: true }),
    TextAlign.configure({ types: ["heading", "paragraph"] }),
    Subscript,
    Superscript,
    LinkExt.configure({ openOnClick: false, autolink: true, isAllowedUri: (url) => /^(https?:|mailto:)/i.test(url) || (!!placeholders && PLACEHOLDER_URL.test(url)) }),
    Table.configure({ resizable: true }),
    TableRow,
    TableHeader,
    TableCell,
    Image.configure({ allowBase64: true }),
    TaskList,
    TaskItem.configure({ nested: true }),
    Placeholder.configure({ placeholder: placeholder || "Start typing…" }),
    CharacterCount.configure({ limit: maxChars ?? null }),
    ParagraphFormat,
    Search,
  ]);
  const [initialContent] = useState(() => toEditorHtml(value, legacy));
  const [editorProps] = useState<EditorOptions["editorProps"]>(() => ({
    attributes: {
      class: "rte-content ProseMirror-rte focus:outline-none",
      role: "textbox",
      "aria-multiline": "true",
      "aria-label": ariaLabel || placeholder || "Rich text editor",
    },
    // Pasted HTML goes through the same allowlist the views use.
    transformPastedHTML: (html) => sanitizeHtml(html),
    handlePaste: (_view, event) => insertFiles(Array.from(event.clipboardData?.files || [])),
    handleDrop: (view, event) => {
      const files = Array.from((event as DragEvent).dataTransfer?.files || []);
      if (!files.length) return false;
      const pos = view.posAtCoords({ left: (event as DragEvent).clientX, top: (event as DragEvent).clientY })?.pos;
      event.preventDefault();
      return insertFiles(files, pos);
    },
  }));
  const editor = useEditor({
    immediatelyRender: false, // app-router SSR safety
    extensions,
    content: initialContent,
    autofocus: autoFocus ? "end" : false,
    editable: !disabled,
    editorProps,
    onUpdate: ({ editor: ed }) => {
      const html = ed.isEmpty ? "" : ed.getHTML();
      lastEmitted.current = html;
      onChange(html);
    },
    onFocus: () => setPeek(false),
    // React error #185 (qa7): Tiptap's legacy default re-renders on EVERY transaction through a sync-lane
    // useSyncExternalStore update. Focus/blur transactions fire synchronously while the ticket page commits
    // (a rail select or dialog takes focus, the composer remounts after Send), so each commit re-rendered the
    // editor, whose commit moved focus again: >50 nested sync updates. Re-render only when something the
    // ribbon / status bar / find bar shows changed (meta-only transactions keep these same objects).
    shouldRerenderOnTransaction: false,
  });
  useEditorState({
    editor,
    selector: ({ editor: ed }) => (ed ? [ed.state.doc, ed.state.selection, ed.state.storedMarks, searchKey.getState(ed.state)] : null),
    equalityFn: (a, b) => a === b || (!!a && !!b && a.every((v, i) => v === b[i])),
  });
  const editorRef = useRef(editor);
  editorRef.current = editor;

  // Parent replaced the value (reset / template / canned reply): re-seed.
  useEffect(() => {
    if (!editor || value === lastEmitted.current) return;
    lastEmitted.current = value;
    editor.commands.setContent(toEditorHtml(value, legacy), false);
  }, [editor, value, legacy]);

  useEffect(() => { editor?.setEditable(!disabled); }, [editor, disabled]);
  useEffect(() => { editor?.view.dom.setAttribute("spellcheck", view.spellcheck ? "true" : "false"); }, [editor, view.spellcheck]);
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(""), NOTICE_MS);
    return () => clearTimeout(t);
  }, [notice]);

  // Format painter: the next selection made with the mouse takes the copied formatting.
  useEffect(() => {
    if (!editor || !painter) return;
    const dom = editor.view.dom;
    const onUp = () => setTimeout(() => {
      if (editor.state.selection.empty) return;
      paintMarks(editor, painter);
      setPainter(null);
    }, 0);
    dom.addEventListener("mouseup", onUp);
    return () => dom.removeEventListener("mouseup", onUp);
  }, [editor, painter]);

  // Full screen: Esc leaves, the page behind doesn't scroll.
  useEffect(() => {
    if (!view.fullscreen) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !find && !e.defaultPrevented) { e.preventDefault(); setView({ fullscreen: false }); } };
    document.addEventListener("keydown", onKey);
    return () => { document.body.style.overflow = prev; document.removeEventListener("keydown", onKey); };
  }, [view.fullscreen, find]);

  if (!editor) return <div className="rounded-md border border-slate-200 bg-white" style={{ minHeight: minHeight + 96 }} />;

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    if (k === "f" || k === "h") { e.preventDefault(); setFind(k === "f" ? "find" : "replace"); }
  };
  const ribbonOpen = !view.collapsed || peek;
  const counts = countsOf(editor);
  const page = WIDTHS[view.width];

  const onShellClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const hit = (e.target as HTMLElement).closest?.(OWN_CLICK);
    if (!hit || hit.contains(e.currentTarget)) e.preventDefault();
  };

  return (
    <div onKeyDown={onKeyDown} onClick={onShellClick}
      className={`rte-shell flex flex-col overflow-hidden border border-[#c8ced8] bg-white ${view.fullscreen ? "fixed inset-0 z-[950] rounded-none" : "relative w-full min-w-0 max-w-full rounded-md focus-within:border-[#2b7cd3]"}`}>
      {/* an enclosing <label>'s caption focuses the text, not the first ribbon button */}
      <button type="button" tabIndex={-1} aria-hidden="true" className="sr-only" onClick={() => editor.commands.focus()} />
      {/* tab row + quick access */}
      <div className="flex items-center gap-1 border-b border-[#d5dae2] bg-[#f3f4f7] px-1.5">
        <RBtn label="Undo (Ctrl+Z)" disabled={!editor.can().undo()} onClick={() => editor.chain().focus().undo().run()}><Undo2 size={ICON} /></RBtn>
        <RBtn label="Redo (Ctrl+Y)" disabled={!editor.can().redo()} onClick={() => editor.chain().focus().redo().run()}><Redo2 size={ICON} /></RBtn>
        <span className="mx-1 h-4 w-px bg-[#c8ced8]" />
        <div role="tablist" aria-label="Editor ribbon" className="flex min-w-0 flex-1 overflow-x-auto">
          {TABS.map((t) => (
            <button key={t} type="button" role="tab" aria-selected={tab === t && ribbonOpen}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => { setTab(t); if (view.collapsed) setPeek(!(peek && tab === t)); }}
              onDoubleClick={() => { setView({ collapsed: !view.collapsed }); setPeek(false); }}
              className={`relative whitespace-nowrap px-3 py-1.5 text-[12.5px] ${tab === t && ribbonOpen ? "font-semibold text-[#185abd] after:absolute after:inset-x-2 after:bottom-0 after:h-[2px] after:bg-[#185abd]" : "text-slate-600 hover:text-slate-900"}`}>
              {t}
            </button>
          ))}
        </div>
        <RBtn label={view.collapsed ? "Always show the Ribbon" : "Collapse the Ribbon"}
          onClick={() => { setView({ collapsed: !view.collapsed }); setPeek(false); }}>
          {view.collapsed ? <ChevronDown size={ICON} /> : <ChevronUp size={ICON} />}
        </RBtn>
      </div>

      {ribbonOpen && (
        <div role="tabpanel" aria-label={`${tab} ribbon`} className="flex overflow-x-auto border-b border-[#d5dae2] bg-[#f8f9fb] py-1">
          {tab === "Home" && (
            <HomeTab editor={editor} painter={painter} setPainter={setPainter} showMarks={view.showMarks}
              setShowMarks={(v) => setView({ showMarks: v })} openFind={setFind} notify={notify} />
          )}
          {tab === "Insert" && <InsertTab editor={editor} uploadImage={uploadImage} notify={notify} />}
          {tab === "Layout" && <LayoutTab editor={editor} view={view} setView={setView} />}
          {tab === "Review" && <ReviewTab editor={editor} view={view} setView={setView} />}
          {tab === "View" && <ViewTab view={view} setView={setView} />}
        </div>
      )}

      {find && <FindBar editor={editor} mode={find} setMode={setFind} />}
      {notice && (
        <div role="status" className="flex items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-3 py-1 text-[12px] text-amber-800">
          {notice}
          <button type="button" className="text-amber-700 hover:underline" onClick={() => setNotice("")}>Dismiss</button>
        </div>
      )}
      {painter && <div className="border-b border-sky-200 bg-sky-50 px-3 py-1 text-[12px] text-sky-800">Format Painter: select the text you want to format (Esc or the brush to cancel).</div>}

      <div className={`flex-1 overflow-auto ${view.width === "full" ? "bg-white" : "bg-[#eef0f4] px-3 py-3"}`}
        onClick={(e) => { if (!(e.target as HTMLElement).closest(".ProseMirror")) editor.chain().focus("end").run(); }}>
        <div className={`mx-auto flex flex-col bg-white ${view.width === "full" ? "" : "border border-[#dde1e8] shadow-sm"} ${view.showMarks ? "rte-show-marks" : ""} ${painter ? "rte-painting" : ""}`}
          style={{ maxWidth: page.max, padding: MARGINS[view.margins].pad, zoom: view.zoom / 100, minHeight: view.fullscreen ? "calc(100vh - 170px)" : minHeight }}
          onKeyDown={(e) => { if (e.key === "Escape" && painter) setPainter(null); }}>
          <EditorContent editor={editor} className="flex flex-1 flex-col" />{/* the typing area fills the page: a click anywhere lands in it */}
        </div>
      </div>

      {/* r16: no "0 words 0 characters 100%" on an empty editor: the counts appear with the first character */}
      {(counts.chars > 0 || view.zoom !== 100) && (
        <div className="flex items-center gap-3 border-t border-[#d5dae2] bg-[#f3f4f7] px-3 py-0.5 text-[11px] text-slate-500">
          {counts.chars > 0 && <span>{counts.words} {counts.words === 1 ? "word" : "words"}</span>}
          {counts.chars > 0 && <span>{maxChars ? `${counts.chars} / ${maxChars} characters` : `${counts.chars} characters`}</span>}
          <span className="ml-auto">{view.zoom}%</span>
        </div>
      )}
    </div>
  );
}

export default RichEditor;
