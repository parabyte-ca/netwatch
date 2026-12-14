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

  it('opens the menu from More as a sheet over the page, above the tab bar, scrolling on its own', async () => {
    renderLayout();
    fireEvent.click(await screen.findByRole('button', { name: 'More sections' }));
    const menu = document.getElementById('mobile-menu')!;
    expect(menu.className).toEqual(expect.stringContaining('fixed inset-x-0 top-0'));
    expect(menu.className).toContain('max-h-[calc(100dvh-var(--tabbar-h))]');
    expect(menu.className).toContain('overflow-y-auto');
    expect(menu.className).toContain('overscroll-contain');
    expect(menu.className).toContain('lg:hidden');
    expect(menu.closest('header')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More sections' }));
    expect(document.getElementById('mobile-menu')).toBeNull();
  });
});

describe('Layout page end on a phone', () => {
  it('leaves room under the content for the tab bar', async () => {
    renderLayout();
    const main = (await screen.findByRole('main')) as HTMLElement;
    expect(main.className).toContain('pb-[calc(1.5rem+var(--tabbar-h))]');
  });
});
