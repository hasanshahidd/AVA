"use client";

// Find / Replace bar (Ctrl+F / Ctrl+H). Matches are highlighted by the Search
// extension; Replace keeps the formatting of the text it replaces.
import { useEffect, useState } from "react";
import type { Editor } from "@tiptap/react";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { searchKey } from "./extensions";

export function FindBar({ editor, mode, setMode }: {
  editor: Editor; mode: "find" | "replace"; setMode: (m: "find" | "replace" | null) => void;
}) {
  const [term, setTerm] = useState("");
  const [rep, setRep] = useState("");
  const [matchCase, setMatchCase] = useState(false);
  const st = searchKey.getState(editor.state);
  const matches = st?.matches || [];
  const current = st?.current || 0;

  useEffect(() => { editor.commands.setSearch(term, matchCase, 0); }, [editor, term, matchCase]);
  useEffect(() => () => { editor.commands.setSearch("", false, 0); }, [editor]); // clear highlights on close

  const go = (i: number) => {
    if (!matches.length) return;
    const idx = (i + matches.length) % matches.length;
    editor.chain().setSearch(term, matchCase, idx).setTextSelection(matches[idx]).scrollIntoView().run();
  };
  const replaceOne = () => {
    const m = matches[current];
    if (!m) return;
    editor.chain().command(({ tr }) => { tr.insertText(rep, m.from, m.to); return true; }).run();
  };
  const replaceAll = () => {
    if (!matches.length) return;
    editor.chain().command(({ tr }) => {
      [...matches].reverse().forEach((m) => tr.insertText(rep, m.from, m.to));
      return true;
    }).run();
  };
  const close = () => { setMode(null); editor.commands.focus(); };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    if (e.key === "Enter") { e.preventDefault(); go(current + (e.shiftKey ? -1 : 1)); }
  };
  const input = "h-7 rounded border border-[#c8ced8] bg-white px-2 text-[12.5px] focus:border-[#2b7cd3] focus:outline-none";

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-[#d5dae2] bg-white px-3 py-1.5 text-[12px]" onKeyDown={onKey}>
      <input autoFocus aria-label="Find" placeholder="Find in text" value={term} onChange={(e) => setTerm(e.target.value)} className={`${input} w-44`} />
      <span className="min-w-[64px] tabular-nums text-slate-500">{term ? (matches.length ? `${current + 1} of ${matches.length}` : "No results") : ""}</span>
      <button type="button" title="Previous (Shift+Enter)" aria-label="Previous match" onClick={() => go(current - 1)} disabled={!matches.length}
        className="rounded p-1 hover:bg-slate-100 disabled:opacity-40"><ChevronUp size={14} /></button>
      <button type="button" title="Next (Enter)" aria-label="Next match" onClick={() => go(current + 1)} disabled={!matches.length}
        className="rounded p-1 hover:bg-slate-100 disabled:opacity-40"><ChevronDown size={14} /></button>
      <label className="flex items-center gap-1 text-slate-600"><input type="checkbox" checked={matchCase} onChange={(e) => setMatchCase(e.target.checked)} /> Match case</label>
      {mode === "find" ? (
        <button type="button" onClick={() => setMode("replace")} className="text-[#185abd] hover:underline">Replace…</button>
      ) : (
        <>
          <input aria-label="Replace with" placeholder="Replace with" value={rep} onChange={(e) => setRep(e.target.value)} className={`${input} w-44`} />
          <button type="button" onClick={replaceOne} disabled={!matches.length} className="rounded border border-[#c8ced8] px-2 py-0.5 hover:bg-slate-50 disabled:opacity-40">Replace</button>
          <button type="button" onClick={replaceAll} disabled={!matches.length} className="rounded border border-[#c8ced8] px-2 py-0.5 hover:bg-slate-50 disabled:opacity-40">Replace All</button>
        </>
      )}
      <button type="button" title="Close (Esc)" aria-label="Close find" onClick={close} className="ml-auto rounded p-1 hover:bg-slate-100"><X size={14} /></button>
    </div>
  );
}
