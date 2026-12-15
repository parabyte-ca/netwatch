import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { api } from '../lib/api';
import { usePolling } from '../lib/usePolling';
import { AskPanel } from './AskPanel';
import { UpdateBar } from './UpdateBar';
import { isActive, readPending } from '../lib/updateProgress';
import { ErrorBoundary } from './ErrorBoundary';
import { useAuth } from './AuthGate';
import { InstallButton } from './InstallButton';
import { OfflineBanner } from './OfflineBanner';
import { BottomNav } from './BottomNav';

const NAV = [
  { to: '/', label: 'Overview', end: true },
  { to: '/health-score', label: 'Health' },
  { to: '/targets', label: 'Targets' },
  { to: '/devices', label: 'Devices' },
  { to: '/exposure', label: 'Exposure' },
  { to: '/dns', label: 'DNS' },
  { to: '/timeline', label: 'Timeline' },
  { to: '/map', label: 'Map' },
  { to: '/diagnosis', label: 'Diagnosis' },
  { to: '/diagnostics', label: 'Diagnostics' },
  { to: '/system', label: 'System' },
  { to: '/admin', label: 'Admin' },
];

const link = ({ isActive }: { isActive: boolean }) =>
  `whitespace-nowrap rounded-md px-3 py-1.5 text-sm ${isActive ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-white'}`;

const mobileLink = ({ isActive }: { isActive: boolean }) =>
  `block rounded-md px-3 py-2.5 text-base ${isActive ? 'bg-slate-800 text-white' : 'text-slate-300 hover:bg-slate-800/60'}`;

export function Layout() {
  const { username, logout } = useAuth();
  const { data: sys, error } = usePolling(api.system, 60_000);
  const [fast, setFast] = useState(false);
  const { data: upd, error: updError } = usePolling(api.updates, fast ? 5_000 : 300_000);
  const busy = !!upd && isActive(upd.progress.state);
  // Poll quickly only while an update runs (or one started here is restarting NetWatch).
  useEffect(() => setFast(busy || (!!updError && !!readPending())), [busy, updError]);
  const [open, setOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setOpen(false), [location.pathname]);

  const badge = busy ? (
    <Link to="/system" className="whitespace-nowrap rounded-full bg-sky-900/60 px-2.5 py-1 text-xs text-sky-200">Updating…</Link>
  ) : upd?.update_available ? (
    <Link to="/system" className="whitespace-nowrap rounded-full bg-emerald-900/60 px-2.5 py-1 text-xs text-emerald-200 hover:bg-emerald-800/60">
      Update: v{upd.available[0]?.version}
    </Link>
  ) : null;
  const status = error ? (
    <span className="text-rose-400">API unreachable</span>
  ) : sys ? (
    <span title={sys.default_route ? `via ${sys.default_route.interface}` : undefined}>
      v{sys.version}
      {sys.default_route && <> · gateway {sys.default_route.gateway}</>}
    </span>
  ) : null;

  return (
    <div className="min-h-screen">
      <UpdateBar summary={upd} offline={!!updError} />
      <OfflineBanner hidden={busy || !!readPending()} />
      {/* On a phone the header is a slim strip (logo and the update badge) that scrolls away with the
          page: the tab bar below holds the navigation, and More opens the full menu as a sheet over
          the page. Desktop keeps the full header. */}
      <header
        className="border-b border-slate-800 bg-slate-900 pt-[env(safe-area-inset-top)] lg:bg-slate-900/60 print:hidden"
      >
        <div className="mx-auto flex max-w-7xl items-center gap-x-6 px-4 py-2 lg:py-3">
          <Link to="/" className="flex shrink-0 items-center gap-2">
            <img src="/favicon.svg" alt="" className="h-6 w-6" />
            <span className="font-semibold tracking-tight text-white">NetWatch</span>
          </Link>
          <nav className="hidden gap-1 lg:flex" aria-label="Main">
            {NAV.map((n) => (
              <NavLink key={n.to} to={n.to} end={n.end} className={link}>
                {n.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto hidden items-center gap-4 text-xs text-slate-500 lg:flex">
            {badge}
            {status}
            <InstallButton className="text-sky-400 hover:text-sky-300" />
            <span className="text-slate-400">{username}</span>
            <button onClick={() => void logout()} className="text-slate-400 hover:text-white">
              Sign out
            </button>
          </div>
          <div className="ml-auto flex items-center gap-3 lg:hidden">{badge}</div>
        </div>
      </header>
      {/* Always mounted so it can slide: it sits above the screen when closed (and is out of reach of
          focus and screen readers), and slides down over the page when More is tapped. */}
      <div
        id="mobile-menu"
        aria-label="Menu"
        inert={!open}
        aria-hidden={!open}
        className={`fixed inset-x-0 top-0 z-30 max-h-[calc(100dvh-var(--tabbar-h))] overflow-y-auto overscroll-contain border-b border-slate-800 bg-slate-900 px-4 pb-4 pt-[calc(env(safe-area-inset-top)+0.5rem)] shadow-xl transition-[transform,visibility] duration-300 ease-out motion-reduce:transition-none lg:hidden ${open ? 'visible translate-y-0' : 'invisible -translate-y-full'}`}
      >
          <nav className="grid gap-1" aria-label="Main">
            {NAV.map((n) => (
              <NavLink key={n.to} to={n.to} end={n.end} className={mobileLink}>
                {n.label}
              </NavLink>
            ))}
            <InstallButton className="block w-full rounded-md px-3 py-2.5 text-left text-base text-sky-400 hover:bg-slate-800/60" />
          </nav>
          <div className="mt-3 flex items-center justify-between border-t border-slate-800 pt-3 text-sm text-slate-400">
            <span className="truncate">{status}</span>
            <span className="flex shrink-0 items-center gap-4">
              <span>{username}</span>
              <button onClick={() => void logout()} className="text-slate-300 hover:text-white">
                Sign out
              </button>
            </span>
          </div>
      </div>
      <main className="mx-auto max-w-7xl px-4 pb-[calc(1.5rem+var(--tabbar-h))] pt-4 lg:pt-6">
        <ErrorBoundary key={location.pathname}>
          <Outlet />
        </ErrorBoundary>
        <ErrorBoundary label="Ask NetWatch" compact>
          <AskPanel />
        </ErrorBoundary>
      </main>
      <BottomNav menuOpen={open} onMore={() => setOpen((o) => !o)} />
    </div>
  );
}
