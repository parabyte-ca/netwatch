import { NavLink } from 'react-router-dom';

/** The phone tab bar: the four most-used sections, plus More (the full menu). Hidden on desktop. */
export const TABS = [
  { to: '/', label: 'Overview', end: true, icon: 'M3 12l9-8 9 8M5 10v10h5v-6h4v6h5V10' },
  { to: '/devices', label: 'Devices', icon: 'M4 5h16v10H4zM8 19h8M12 15v4' },
  { to: '/map', label: 'Map', icon: 'M5 6a2 2 0 100 .01M19 6a2 2 0 100 .01M12 18a2 2 0 100 .01M6.5 7.5L11 16M17.5 7.5L13 16M7 6h10' },
  { to: '/dns', label: 'DNS', icon: 'M12 3a9 9 0 100 18 9 9 0 000-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18' },
] as const;

export function BottomNav({ menuOpen, onMore }: { menuOpen: boolean; onMore: () => void }) {
  const item = 'flex h-full flex-col items-center justify-center gap-0.5 text-[11px] font-medium';
  return (
    <nav
      aria-label="Sections"
      className="fixed inset-x-0 bottom-0 z-40 border-t border-slate-800 bg-slate-900/95 backdrop-blur lg:hidden print:hidden pb-[env(safe-area-inset-bottom)]"
    >
      <ul className="grid h-[3.75rem] grid-cols-5">
        {TABS.map((t) => (
          <li key={t.to}>
            <NavLink
              to={t.to}
              end={'end' in t ? t.end : false}
              className={({ isActive }) => `${item} ${isActive && !menuOpen ? 'text-sky-400' : 'text-slate-400'}`}
            >
              <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                <path d={t.icon} />
              </svg>
              {t.label}
            </NavLink>
          </li>
        ))}
        <li>
          <button
            type="button"
            onClick={onMore}
            aria-expanded={menuOpen}
            aria-controls="mobile-menu"
            aria-label="More sections"
            className={`${item} w-full ${menuOpen ? 'text-sky-400' : 'text-slate-400'}`}
          >
            <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
              <path d="M4 7h16M4 12h16M4 17h16" />
            </svg>
            More
          </button>
        </li>
      </ul>
    </nav>
  );
}
