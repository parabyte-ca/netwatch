import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AuthGate } from './AuthGate';
import { Layout } from './Layout';

afterEach(() => vi.restoreAllMocks());

function renderLayout() {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) =>
    String(input) === '/api/auth/status'
      ? new Response(JSON.stringify({ setup_required: false, authenticated: true, username: 'admin' }))
      : new Response(JSON.stringify({ detail: 'not in this test' }), { status: 404 }),
  );
  return render(
    <MemoryRouter>
      <AuthGate>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<p>page</p>} />
          </Route>
        </Routes>
      </AuthGate>
    </MemoryRouter>,
  );
}

// jsdom has no layout, so these guard the classes; the scrolling itself is checked in a browser.
describe('Layout installed-app chrome', () => {
  it('pads the header for the notch and shows the phone tab bar', async () => {
    renderLayout();
    const header = (await screen.findByRole('banner')) as HTMLElement;
    expect(header.className).toContain('pt-[env(safe-area-inset-top)]');
    expect(screen.getByRole('navigation', { name: 'Sections' })).toBeInTheDocument();
  });
});

describe('Layout header on a phone', () => {
  it('is a slim strip that scrolls away, and the desktop header keeps its background', async () => {
    renderLayout();
    const header = (await screen.findByRole('banner')) as HTMLElement;
    const cls = header.className.split(' ');
    expect(cls).not.toContain('sticky'); // the tab bar is the fixed chrome on a phone
    expect(cls).toContain('bg-slate-900');
    expect(cls).toContain('lg:bg-slate-900/60');
    expect(cls).toContain('print:hidden');
    expect(screen.queryByRole('button', { name: 'Open menu' })).not.toBeInTheDocument(); // More does it
  });

  it('slides the menu in from the top when More is tapped and out again, never popping in', async () => {
    renderLayout();
    await screen.findByRole('banner');
    const menu = document.getElementById('mobile-menu')!;
    // Closed: above the screen, unreachable by keyboard and screen readers, but still mounted so it can slide.
    expect(menu.className).toContain('-translate-y-full');
    expect(menu.className).toContain('invisible');
    expect(menu.hasAttribute('inert')).toBe(true);
    expect(menu).toHaveAttribute('aria-hidden', 'true');
    expect(menu.className).toContain('transition-[transform,visibility]');
    expect(menu.className).toContain('motion-reduce:transition-none');
    fireEvent.click(screen.getByRole('button', { name: 'More sections' }));
    expect(menu.className).toContain('translate-y-0');
    expect(menu.className).not.toContain('-translate-y-full');
    expect(menu.hasAttribute('inert')).toBe(false);
    expect(menu).toHaveAttribute('aria-hidden', 'false');
    expect(menu.className).toEqual(expect.stringContaining('fixed inset-x-0 top-0'));
    expect(menu.className).toContain('max-h-[calc(100dvh-var(--tabbar-h))]');
    expect(menu.className).toContain('overflow-y-auto');
    expect(menu.className).toContain('overscroll-contain');
    expect(menu.className).toContain('lg:hidden');
    expect(menu.closest('header')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More sections' }));
    expect(menu.className).toContain('-translate-y-full');
    expect(menu.hasAttribute('inert')).toBe(true);
  });
});

describe('Layout page end on a phone', () => {
  it('leaves room under the content for the tab bar', async () => {
    renderLayout();
    const main = (await screen.findByRole('main')) as HTMLElement;
    expect(main.className).toContain('pb-[calc(1.5rem+var(--tabbar-h))]');
  });
});
