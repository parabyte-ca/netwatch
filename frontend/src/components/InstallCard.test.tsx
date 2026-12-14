import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { listenForInstallPrompt, resetInstallPrompt } from './InstallButton';
import { InstallCard } from './InstallCard';

afterEach(() => {
  act(() => resetInstallPrompt());
  vi.restoreAllMocks();
});

describe('InstallCard window mode', () => {
  const stub = (matching: string) =>
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes(matching), media: q, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['standalone', /full screen app\. If the browser still draws/],
    ['minimal-ui', /small browser toolbar/],
    ['none', /ordinary browser tab/],
  ])('says what the window runs as: %s', (mode, text) => {
    stub(mode);
    render(<InstallCard />);
    expect(screen.getByTestId('display-mode')).toHaveTextContent(text);
  });
});

describe('InstallCard', () => {
  it('explains how to install when the browser offers nothing', () => {
    render(<InstallCard />);
    expect(screen.getByText(/Use your browser/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Install NetWatch' })).not.toBeInTheDocument();
  });

  it('offers the browser prompt and says so when it is declined', async () => {
    listenForInstallPrompt();
    render(<InstallCard />);
    const e = new Event('beforeinstallprompt', { cancelable: true }) as Event & Record<string, unknown>;
    e.prompt = vi.fn().mockResolvedValue(undefined);
    e.userChoice = Promise.resolve({ outcome: 'dismissed' });
    act(() => {
      window.dispatchEvent(e);
    });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Install NetWatch' })));
    expect(e.prompt).toHaveBeenCalled();
    expect(screen.getByText(/Not installed/)).toBeInTheDocument();
  });
});
