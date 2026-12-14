import { useState } from 'react';
import { displayMode, promptInstall, useInstallState } from './InstallButton';

const MODE_NOTE = {
  standalone:
    'This window runs as a full screen app. If the browser still draws a bar with the address at the top, it thinks the page is outside the app (check anything in front of NetWatch that redirects to another address).',
  'minimal-ui':
    'This window runs as an app with a small browser toolbar. Remove the home-screen icon and install again from this card to get the full screen app.',
  browser: 'This is an ordinary browser tab. Open NetWatch from the home-screen icon (or install it) to get the full screen app.',
} as const;

/** Admin card: install NetWatch on this phone or computer, in its own window. */
export function InstallCard() {
  const state = useInstallState();
  const [declined, setDeclined] = useState(false);
  return (
    <section className="rounded-lg bg-slate-900 p-4 ring-1 ring-slate-800" aria-label="Install the app">
      <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-slate-400">Install the app</h2>
      <p className="mb-3 text-sm text-slate-400">
        Open NetWatch from your home screen or dock in its own window, without the browser bar. Pages and data always come
        from NetWatch; nothing private is kept on the device.
      </p>
      <p className="mb-3 text-xs text-slate-500" data-testid="display-mode">{MODE_NOTE[displayMode()]}</p>
      {state === 'installed' && <p className="text-sm text-emerald-300">Installed on this device.</p>}
      {state === 'available' && (
        <div className="space-y-2">
          <button
            type="button"
            className="rounded-md bg-sky-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-sky-500"
            onClick={async () => setDeclined(!(await promptInstall()))}
          >
            Install NetWatch
          </button>
        </div>
      )}
      {declined && state !== 'installed' && (
        <p className="text-xs text-slate-400">Not installed. You can install it any time from this browser's menu.</p>
      )}
      {state === 'ios' && (
        <p className="text-sm text-slate-300">
          In Safari, tap <strong>Share</strong>, then <strong>Add to Home Screen</strong>, then <strong>Add</strong>.
        </p>
      )}
      {state === 'unsupported' && (
        <p className="text-sm text-slate-400">
          Use your browser&apos;s menu: <strong>Install NetWatch</strong> in Chrome or Edge, or Share, then Add to Home Screen in
          Safari. Installing needs HTTPS (or localhost).
        </p>
      )}
    </section>
  );
}
