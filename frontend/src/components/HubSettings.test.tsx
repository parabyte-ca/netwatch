import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { HubChange, HubChanges } from '../lib/api';
import { HubSettings } from './HubSettings';

afterEach(() => vi.restoreAllMocks());

const change = (over: Partial<HubChange> = {}): HubChange => ({
  ts_ms: Date.now() - 60_000, setting: 'upnp', label: 'UPnP', outcome: 'applied', before: true, after: false, reply: null, ...over,
});
type Call = { url: string; method: string; body?: Record<string, unknown> };

function mock(opts: { actions?: boolean; dmz?: string | null; known?: boolean; changes?: HubChange[]; reply?: HubChange }, calls: Call[]) {
  const changes: HubChanges = { actions: opts.actions ?? true, changes: opts.changes ?? [] };
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const json = (v: unknown) => new Response(JSON.stringify(v));
    if (url === '/api/admin/hub/changes') return json(changes);
    if (url.startsWith('/api/exposure')) return json({ hub: { upnp_enabled: true, dmz_host: opts.dmz ?? null, dmz_known: opts.known ?? true } });
    if (url.startsWith('/api/devices')) return json({ now_ms: 1, devices: [{ id: 5, label: 'Plex NAS', last_ip: '192.168.2.15', merged_into: null }, { id: 6, label: 'No address', last_ip: null, merged_into: null }] });
    if (url.startsWith('/api/admin/hub/') && method === 'PUT') {
      calls.push({ url, method, body: JSON.parse(String(init?.body)) });
      return json(opts.reply ?? change());
    }
    return json({});
  });
}

describe('HubSettings', () => {
  it('says it is off when Home Hub actions are off', async () => {
    mock({ actions: false }, []);
    render(<HubSettings />);
    expect(await screen.findByText(/Home Hub actions \(change settings\)/)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('turns UPnP off only after confirming, and reports what the Hub did', async () => {
    const calls: Call[] = [];
    mock({}, calls);
    render(<HubSettings />);
    const box = await screen.findByRole('checkbox');
    await waitFor(() => expect(box).toBeEnabled());
    fireEvent.click(box);
    expect(calls).toHaveLength(0);
    const dlg = await screen.findByRole('dialog');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Turn UPnP off' }));
    await waitFor(() => expect(calls).toContainEqual({ url: '/api/admin/hub/upnp', method: 'PUT', body: { enabled: false } }));
    expect(await screen.findByText('UPnP: done.')).toBeInTheDocument();
  });

  it('puts a device in the DMZ with a danger confirmation naming it', async () => {
    const calls: Call[] = [];
    mock({ reply: change({ setting: 'dmz', label: 'DMZ', before: null, after: '192.168.2.15' }) }, calls);
    render(<HubSettings />);
    const pick = (await screen.findByLabelText('DMZ device')) as HTMLSelectElement;
    await waitFor(() => expect(pick.options.length).toBe(2)); // placeholder + the one with an address
    fireEvent.change(pick, { target: { value: '5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Turn DMZ on' }));
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent('Plex NAS');
    expect(dlg).toHaveTextContent('every port');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Turn DMZ on' }));
    await waitFor(() => expect(calls).toContainEqual({ url: '/api/admin/hub/dmz', method: 'PUT', body: { enabled: true, host: '192.168.2.15' } }));
  });

  it('turns an active DMZ off, and lists past changes with the Hub\'s words when one failed', async () => {
    const calls: Call[] = [];
    mock({ dmz: '192.168.2.15', changes: [change({ outcome: 'refused', reply: 'XMO_NOT_WRITABLE_ERR' })], reply: change({ setting: 'dmz', label: 'DMZ', before: '192.168.2.15', after: null }) }, calls);
    render(<HubSettings />);
    expect(await screen.findByText(/DMZ on → 192.168.2.15/)).toBeInTheDocument();
    const list = screen.getByRole('list', { name: 'Changes to the Hub' });
    expect(list).toHaveTextContent('the Hub refused it (XMO_NOT_WRITABLE_ERR)');
    fireEvent.click(screen.getByRole('button', { name: 'Turn DMZ off' }));
    const dlg = await screen.findByRole('dialog');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Turn DMZ off' }));
    await waitFor(() => expect(calls).toContainEqual({ url: '/api/admin/hub/dmz', method: 'PUT', body: { enabled: false } }));
  });

  it('stays hidden when the reply is not a change list', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'));
    const { container } = render(<HubSettings />);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
