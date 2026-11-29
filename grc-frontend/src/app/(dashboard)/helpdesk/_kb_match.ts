/**
 * Help articles that fit a short text (a request name, an issue's subject) by their title. A text with two or
 * more distinctive words needs at least two of them in the title, so the "Application Access" request no
 * longer pulls in every article that says "access". Drafts and archived articles never show.
 * Pure: checked by scripts/helpdesk-nav.selftest.mjs.
 */
const STOP = new Set([
  "need", "needs", "want", "with", "from", "into", "when", "what", "that", "this", "have", "please", "help",
  "request", "issue", "problem", "about", "after", "before", "does", "cannot", "still", "just", "some", "your",
]);
const HIDDEN = /draft|archiv/i;

export function kbWords(text: string): string[] {
  return Array.from(new Set((text.toLowerCase().match(/[a-z0-9]{4,}/g) || []).filter((w) => !STOP.has(w))));
}

export function matchArticles<T extends { title?: string | null; status?: string | null }>(
  text: string, articles: T[], limit = 3,
): T[] {
  const words = kbWords(text);
  if (!words.length) return [];
  const need = Math.min(2, words.length);
  return articles
    .filter((a) => !HIDDEN.test(a.status || ""))
    .map((a) => {
      const title = (a.title || "").toLowerCase();
      return { a, score: words.filter((w) => title.includes(w)).length };
    })
    .filter((x) => x.score >= need)
    .sort((x, y) => y.score - x.score)
    .slice(0, limit)
    .map((x) => x.a);
}
