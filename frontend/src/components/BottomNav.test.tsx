import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { BottomNav } from './BottomNav';

function renderNav(path = '/devices', menuOpen = false, onMore = vi.fn()) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <BottomNav menuOpen={menuOpen} onMore={onMore} />
    </MemoryRouter>,
  );
  return onMore;
}

describe('BottomNav', () => {
  it('holds four sections plus More, is phone-only and clears the home indicator', () => {
    renderNav();
    const nav = screen.getByRole('navigation', { name: 'Sections' });
    expect(nav.className).toContain('lg:hidden');
    expect(nav.className).toContain('fixed');
    expect(nav.className).toContain('pb-[env(safe-area-inset-bottom)]');
    expect(screen.getAllByRole('link').map((a) => a.textContent)).toEqual(['Overview', 'Devices', 'Map', 'DNS']);
    expect(screen.getByRole('button', { name: 'More sections' })).toBeInTheDocument();
  });

  it('marks the current section and More opens the menu', () => {
    const onMore = renderNav('/map');
    expect(screen.getByRole('link', { name: 'Map' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'DNS' })).not.toHaveAttribute('aria-current');
    fireEvent.click(screen.getByRole('button', { name: 'More sections' }));
    expect(onMore).toHaveBeenCalled();
  });

  it('highlights More, not the section, while the menu is open', () => {
    renderNav('/map', true);
    expect(screen.getByRole('link', { name: 'Map' }).className).toContain('text-slate-400');
    expect(screen.getByRole('button', { name: 'More sections' }).className).toContain('text-sky-400');
  });
});
