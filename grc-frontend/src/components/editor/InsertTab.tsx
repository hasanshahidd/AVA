"use client";

// Ribbon "Insert" tab: Tables, Pictures, Links, and the text/symbol inserts.
import { useRef, useState } from "react";
import type { Editor } from "@tiptap/react";
import {
  CalendarClock, Code, ImagePlus, Link2, ListChecks, Minus, Quote, SquareCode, Table as TableIcon, Unlink,
} from "lucide-react";
import { BIG, ICON, BigBtn, Dropdown, MenuItem, RBtn, RGroup, Row, Rows, TableGrid } from "./RibbonParts";

/** Inline (data URL) pictures are capped so a pasted screenshot can't bloat the record. */
export const MAX_INLINE_IMAGE_BYTES = 300 * 1024;
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];

const SYMBOLS = (
  "© ® ™ § ¶ † ‡ • … – — ± × ÷ ° µ ‰ € £ ¥ ¢ ¤ ← → ↑ ↓ ↔ ⇒ ⇔ ≤ ≥ ≠ ≈ ∞ √ ∑ ∏ ∫ ∆ ∂ π Ω α β γ δ λ σ θ ½ ¼ ¾ ¹ ² ³ ✓ ✗ ★ ☆ ♦ ■ □ ▲ ▼ « » ¿ ¡"
).split(" ");

/** Upload through `uploadImage` (ticket/article attachment) when given, else embed a
 *  small data URL. Throws an Error with a user-facing message. */
export async function imageSrcFromFile(file: File, uploadImage?: (file: File) => Promise<string>): Promise<string> {
  if (!IMAGE_TYPES.includes(file.type)) throw new Error("Pictures must be PNG, JPEG, GIF or WebP.");
  if (uploadImage) {
    try { return await uploadImage(file); } catch (e: any) {
      throw new Error(`Couldn't upload the picture${e?.message ? `: ${e.message}` : "."}`);
    }
  }
  if (file.size > MAX_INLINE_IMAGE_BYTES) {
    throw new Error(`That picture is ${Math.round(file.size / 1024)} KB. Pictures here can be up to ${MAX_INLINE_IMAGE_BYTES / 1024} KB; crop or compress it first.`);
  }
  return new Promise<string>((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(String(r.result));
    r.onerror = () => rej(new Error("Couldn't read the picture."));
    r.readAsDataURL(file);
  });
}

function dateFormats(d: Date): string[] {
  const two = (n: number) => String(n).padStart(2, "0");
  const time = `${two(d.getHours())}:${two(d.getMinutes())}`;
  return [
    d.toLocaleDateString(),
    d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" }),
    d.toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" }),
    `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`,
    `${d.toLocaleDateString()} ${time}`,
    time,
  ];
}

/** Accept http(s)/mailto; add https:// to a bare domain; refuse everything else. */
export function normaliseUrl(raw: string): string | null {
  const v = raw.trim();
  if (!v) return null;
  if (/^(https?:\/\/|mailto:)/i.test(v)) return v;
  if (/^[\w-]+(\.[\w-]+)+([/?#].*)?$/.test(v)) return `https://${v}`;
  if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v)) return `mailto:${v}`;
  return null;
}

function LinkPanel({ editor, close }: { editor: Editor; close: () => void }) {
  const [url, setUrl] = useState<string>((editor.getAttributes("link").href as string) || "");
  const [text, setText] = useState("");
  const [err, setErr] = useState("");
  const needsText = editor.state.selection.empty && !editor.isActive("link");
  const apply = () => {
    const href = normaliseUrl(url);
    if (!href) { setErr("Enter a web address (https://…) or an email address."); return; }
    if (needsText) {
      const label = (text || href).replace(/[<>&]/g, "");
      editor.chain().focus().insertContent({ type: "text", text: label, marks: [{ type: "link", attrs: { href } }] }).run();
    } else {
      editor.chain().focus().extendMarkRange("link").setLink({ href }).run();
    }
    close();
  };
  return (
    <form className="w-[260px] space-y-2 p-1" onSubmit={(e) => { e.preventDefault(); e.stopPropagation(); apply(); }}>
      <label className="block text-[12px]">Address
        <input autoFocus value={url} onChange={(e) => { setUrl(e.target.value); setErr(""); }} placeholder="https://example.com"
          className="mt-0.5 h-8 w-full rounded border border-slate-300 px-2 text-[13px]" />
      </label>
      {needsText && (
        <label className="block text-[12px]">Text to display
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Same as the address"
            className="mt-0.5 h-8 w-full rounded border border-slate-300 px-2 text-[13px]" />
        </label>
      )}
      {err && <div className="text-[12px] text-rose-600">{err}</div>}
      <div className="flex justify-end gap-2">
        {editor.isActive("link") && (
          <button type="button" onClick={() => { editor.chain().focus().extendMarkRange("link").unsetLink().run(); close(); }}
            className="rounded border border-slate-300 px-2.5 py-1 text-[12px] hover:bg-slate-50">Remove link</button>
        )}
        <button type="submit" className="rounded bg-[#005B96] px-2.5 py-1 text-[12px] font-medium text-white hover:bg-[#014A81]">Insert</button>
      </div>
    </form>
  );
}

export function InsertTab({ editor, uploadImage, notify }: {
  editor: Editor;
  uploadImage?: (file: File) => Promise<string>;
  notify: (msg: string) => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const inTable = editor.isActive("table");

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try {
      editor.chain().focus().setImage({ src: await imageSrcFromFile(file, uploadImage), alt: file.name }).run();
    } catch (e: any) {
      notify(e?.message || "Couldn't add the picture. Please try again.");
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <>
      <RGroup label="Tables">
        <Dropdown big label="Table" trigger={<><TableIcon size={BIG} /><span>Table</span></>}>
          {(close) => <TableGrid onPick={(rows, cols) => { editor.chain().focus().insertTable({ rows, cols, withHeaderRow: true }).run(); close(); }} />}
        </Dropdown>
        {inTable && (
          <Rows>
            <Row>
              <RBtn wide label="Insert Row Above" onClick={() => editor.chain().focus().addRowBefore().run()}>Row ↑</RBtn>
              <RBtn wide label="Insert Row Below" onClick={() => editor.chain().focus().addRowAfter().run()}>Row ↓</RBtn>
              <RBtn wide label="Insert Column Left" onClick={() => editor.chain().focus().addColumnBefore().run()}>Col ←</RBtn>
              <RBtn wide label="Insert Column Right" onClick={() => editor.chain().focus().addColumnAfter().run()}>Col →</RBtn>
              <RBtn wide label="Header Row" active={editor.isActive("tableHeader")} onClick={() => editor.chain().focus().toggleHeaderRow().run()}>Header</RBtn>
            </Row>
            <Row>
              <RBtn wide label="Merge Cells" disabled={!editor.can().mergeCells()} onClick={() => editor.chain().focus().mergeCells().run()}>Merge</RBtn>
              <RBtn wide label="Split Cell" disabled={!editor.can().splitCell()} onClick={() => editor.chain().focus().splitCell().run()}>Split</RBtn>
              <RBtn wide label="Delete Row" onClick={() => editor.chain().focus().deleteRow().run()}>Del row</RBtn>
              <RBtn wide label="Delete Column" onClick={() => editor.chain().focus().deleteColumn().run()}>Del col</RBtn>
              <RBtn wide label="Delete Table" onClick={() => editor.chain().focus().deleteTable().run()} className="text-rose-600">Del table</RBtn>
            </Row>
          </Rows>
        )}
      </RGroup>

      <RGroup label="Illustrations">
        <BigBtn label={busy ? "Adding…" : "Pictures"} icon={<ImagePlus size={BIG} />} onClick={() => fileRef.current?.click()} />
        <input ref={fileRef} type="file" accept={IMAGE_TYPES.join(",")} className="hidden" onChange={(e) => onFile(e.target.files?.[0])} />
      </RGroup>

      <RGroup label="Links">
        <Dropdown big label="Link" caret={false} active={editor.isActive("link")} trigger={<><Link2 size={BIG} /><span>Link</span></>}>
          {(close) => <LinkPanel editor={editor} close={close} />}
        </Dropdown>
        {editor.isActive("link") && (
          <RBtn label="Remove Link" onClick={() => editor.chain().focus().extendMarkRange("link").unsetLink().run()}><Unlink size={ICON} /></RBtn>
        )}
      </RGroup>

      <RGroup label="Text">
        <Rows>
          <Row>
            <RBtn wide label="Horizontal Line" onClick={() => editor.chain().focus().setHorizontalRule().run()}><Minus size={ICON} /> Line</RBtn>
            <RBtn wide label="Quote" active={editor.isActive("blockquote")} onClick={() => editor.chain().focus().toggleBlockquote().run()}><Quote size={ICON} /> Quote</RBtn>
            <RBtn wide label="Checklist" active={editor.isActive("taskList")} onClick={() => editor.chain().focus().toggleTaskList().run()}><ListChecks size={ICON} /> Checklist</RBtn>
          </Row>
          <Row>
            <RBtn wide label="Code Block" active={editor.isActive("codeBlock")} onClick={() => editor.chain().focus().toggleCodeBlock().run()}><SquareCode size={ICON} /> Code block</RBtn>
            <RBtn wide label="Inline Code" active={editor.isActive("code")} onClick={() => editor.chain().focus().toggleCode().run()}><Code size={ICON} /> Code</RBtn>
          </Row>
        </Rows>
      </RGroup>

      <RGroup label="Insert">
        <Dropdown big label="Date & Time" trigger={<><CalendarClock size={BIG} /><span>Date &amp; Time</span></>}>
          {(close) => dateFormats(new Date()).map((f) => (
            <MenuItem key={f} onClick={() => { editor.chain().focus().insertContent(f.replace(/[<>&]/g, "")).run(); close(); }}>{f}</MenuItem>
          ))}
        </Dropdown>
        <Dropdown big label="Symbol" trigger={<><span className="text-[20px] leading-[22px]">Ω</span><span>Symbol</span></>}>
          {(close) => (
            <div className="grid w-[264px] grid-cols-10 gap-0.5">
              {SYMBOLS.map((s) => (
                <button key={s} type="button" title={`Insert ${s}`} onMouseDown={(e) => e.preventDefault()}
                  onClick={() => { editor.chain().focus().insertContent(s).run(); close(); }}
                  className="h-6 w-6 rounded border border-transparent text-[14px] hover:border-slate-300 hover:bg-slate-100">{s}</button>
              ))}
            </div>
          )}
        </Dropdown>
      </RGroup>
    </>
  );
}
