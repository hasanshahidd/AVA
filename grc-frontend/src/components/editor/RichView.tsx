"use client";

// Read-only display for a rich-text field. Editor output (HTML) is sanitized and
// rendered; an older plain-text or Markdown value is shown exactly as before:
// pass the old rendering as `children` (e.g. <ReactMarkdown>), or omit it for
// plain text with line breaks kept.
import type { ReactNode } from "react";
import { sanitizeHtml } from "@/app/(dashboard)/helpdesk/_sanitize";
import { isHtml } from "./content";
import "./rich-content.css";

export function RichView({ value, children, className = "" }: { value?: string | null; children?: ReactNode; className?: string }) {
  if (!value) return null;
  if (isHtml(value)) {
    return <div className={`rte-content ${className}`} dangerouslySetInnerHTML={{ __html: sanitizeHtml(value) }} />;
  }
  return <>{children ?? <div className={`whitespace-pre-wrap ${className}`}>{value}</div>}</>;
}

export default RichView;
