import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';

// r18 website widget: /helpdesk-widget may only be framed by this site and the origins in Help Desk Settings →
// Portal → Website widget (read from the backend per request; any failure falls back to this site only).
async function widgetFrameAncestors(req: NextRequest): Promise<string> {
  const host = (req.headers.get('host') || '').split(':')[0].toLowerCase();
  const parts = host.split('.');
  const slug = host.endsWith('.localhost') ? (parts.length === 2 ? parts[0] : '') : parts.length >= 3 ? parts[0] : '';
  const base = (process.env.BACKEND_URL || '').replace(/\/$/, '');
  const url = base ? `${base}/helpdesk/widget/policy` // the /api rewrite strips /api
    : new URL('/api/helpdesk/widget/policy', req.url).toString();
  try {
    const r = await fetch(url, { headers: slug ? { 'X-Tenant-Slug': slug } : {}, cache: 'no-store' });
    const v = r.ok ? (await r.json())?.frame_ancestors : null;
    if (typeof v === 'string' && /^'self'( https?:\/\/[a-z0-9.-]+(:\d{1,5})?)*$/.test(v)) return v;
  } catch { /* backend unreachable: this site only */ }
  return "'self'";
}

export async function middleware(req: NextRequest) {
  if (req.nextUrl.pathname === '/helpdesk-widget') {
    const res = NextResponse.next();
    res.headers.set('Content-Security-Policy', `frame-ancestors ${await widgetFrameAncestors(req)}`);
    return res;
  }
  // Ava: the GRC tenant "complyverse" was renamed to "ava". Any stale
  // complyverse/compliverse subdomain 308-redirects to the live "ava" workspace,
  // so the old address no longer serves a dead login page.
  const host = req.headers.get('host') || '';
  if (/^compl[iy]verse\./i.test(host)) {
    const url = new URL(req.url);
    url.host = host.replace(/^compl[iy]verse\./i, 'ava.');
    return NextResponse.redirect(url, 308);
  }
  return NextResponse.next();
}

export const config = {
  // Pages only — leave the API proxy, Next internals and static icons alone.
  matcher: ['/((?!api|_next/static|_next/image|favicon.ico|favicon.svg|icon.svg).*)'],
};
