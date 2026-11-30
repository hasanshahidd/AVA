'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import apiClient from '@/lib/api';
import {
  IDLE_LOGOUT_KEY, LAST_ACTIVITY_KEY, idleMsLeft, latestActivity, readShared, writeShared,
} from '@/lib/idleShared';

/**
 * Browser-side idle-timeout sentinel.
 *
 * Watches for keyboard / mouse / touch activity. After `idleMinutes` of
 * inactivity it shows a "you're about to be signed out" warning; if the
 * user doesn't respond within 60 more seconds it calls /auth/logout, wipes
 * localStorage, and redirects to /login?reason=idle.
 *
 * The server enforces idle timeout independently (see
 * `auth_router.require_auth`'s `is_session_idle` check). This component is
 * the UX layer — it gives the user a clean handoff to the login screen
 * instead of a generic 401 on their next click.
 *
 * The idle window is read from /auth/me (session_idle_timeout_minutes), which
 * every signed-in user can read and which never answers 401: /admin/password-policy
 * did for some sessions and left a console error. If it can't be read we keep a
 * safe 30-min default; we never crash the dashboard over the policy lookup.
 *
 * Tabs share one token, so they share last activity too (localStorage + the `storage` event): a tab only
 * signs out when every tab has been idle past the window, and an idle sign-out sends every tab to the
 * same /login?reason=idle.
 */
export default function IdleLogout() {
  const router = useRouter();
  const [idleMinutes, setIdleMinutes] = useState<number>(30);
  const [warning, setWarning] = useState<boolean>(false);
  const lastActivityRef = useRef<number>(Date.now());
  const lastWrittenRef = useRef<number>(0);
  const warningTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const logoutTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Load idle timeout from the policy endpoint once on mount. If it fails,
  // stick with the 30-min default.
  useEffect(() => {
    let cancelled = false;
    apiClient
      .get('/auth/me')
      .then((r) => {
        if (cancelled) return;
        const t = r?.data?.session_idle_timeout_minutes;
        if (typeof t === 'number' && t >= 5 && t <= 1440) {
          setIdleMinutes(t);
        }
      })
      .catch(() => {
        /* keep default */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Main idle loop — re-arms on every activity event.
  useEffect(() => {
    const clearTimers = () => {
      if (warningTimerRef.current) clearTimeout(warningTimerRef.current);
      if (logoutTimerRef.current) clearTimeout(logoutTimerRef.current);
      warningTimerRef.current = null;
      logoutTimerRef.current = null;
    };

    const performLogout = async () => {
      writeShared(IDLE_LOGOUT_KEY, String(Date.now())); // the other tabs follow to the same message
      try {
        await apiClient.post('/auth/logout');
      } catch {
        /* network may be down — still wipe local state */
      }
      try {
        localStorage.removeItem('token');
        localStorage.removeItem('user');
        localStorage.removeItem('tenant');
      } catch {
        /* ignore quota errors */
      }
      router.replace('/login?reason=idle');
    };

    const idleMs = idleMinutes * 60_000;
    // time left counts from the newest activity in ANY tab
    const msLeft = () =>
      idleMsLeft(latestActivity(lastActivityRef.current, readShared(LAST_ACTIVITY_KEY)), Date.now(), idleMs);

    const armTimers = () => {
      clearTimers();
      const left = msLeft();
      // Show warning 60s before the end — gives user 60s to click to stay.
      warningTimerRef.current = setTimeout(() => {
        if (msLeft() > 60_000) armTimers(); // another tab was used meanwhile
        else setWarning(true);
      }, Math.max(0, left - 60_000));
      // Hard logout when every tab has been idle for idleMinutes.
      logoutTimerRef.current = setTimeout(() => {
        if (msLeft() > 0) { setWarning(false); armTimers(); }
        else void performLogout();
      }, left);
    };

    const onActivity = () => {
      const now = Date.now();
      lastActivityRef.current = now;
      if (now - lastWrittenRef.current > 5_000) { // throttled: mousemove fires constantly
        lastWrittenRef.current = now;
        writeShared(LAST_ACTIVITY_KEY, String(now));
      }
      if (warning) setWarning(false);
      armTimers();
    };

    const onStorage = (e: StorageEvent) => {
      if (e.key === LAST_ACTIVITY_KEY) {
        if (warning) setWarning(false);
        armTimers();
      } else if (e.key === IDLE_LOGOUT_KEY && e.newValue) {
        clearTimers();
        router.replace('/login?reason=idle');
      }
    };

    armTimers();
    const events: string[] = [ // visibilitychange is a document event that also reaches window
      'mousemove',
      'mousedown',
      'keydown',
      'scroll',
      'touchstart',
      'visibilitychange',
    ];
    events.forEach((e) => window.addEventListener(e, onActivity, { passive: true }));
    window.addEventListener('storage', onStorage);

    return () => {
      clearTimers();
      events.forEach((e) => window.removeEventListener(e, onActivity));
      window.removeEventListener('storage', onStorage);
    };
  }, [idleMinutes, warning, router]);

  if (!warning) return null;

  // Small inline banner — intentionally light-weight so it doesn't depend on
  // any modal/dialog primitive that might not be available everywhere.
  return (
    <div
      role="alert"
      className="fixed bottom-4 right-4 z-50 max-w-sm rounded-lg border border-amber-300 bg-amber-50 p-4 shadow-lg"
      onClick={() => {
        lastActivityRef.current = Date.now();
        writeShared(LAST_ACTIVITY_KEY, String(lastActivityRef.current));
        setWarning(false);
      }}
    >
      <p className="text-sm font-semibold text-amber-900">
        You'll be signed out for inactivity in 60 seconds.
      </p>
      <p className="mt-1 text-xs text-amber-800">
        Click anywhere or move the mouse to stay signed in.
      </p>
    </div>
  );
}
