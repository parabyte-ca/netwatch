import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Exposure } from './Exposure';

afterEach(() => vi.restoreAllMocks());

const summary = {
  latest: { id: 1, ts_ms: 1_760_000_000_000, trigger: 'manual', status: 'ok', hosts: 2, open_ports: 3 },
  running: false,
  progress: null,
  nightly: true,
  hub_configured: true,
  hub_read: true,
  hub: { upnp_enabled: true, dmz_host: null, dmz_known: true },
  forwards: [
    { enabled: true, protocol: 'TCP', external_port: 32400, external_port_end: null, internal_ip: '192.168.2.15', internal_port: 32400, description: 'Plex', origin: 'manual', device_id: 5, device_label: 'TrueNAS' },
    { enabled: true, protocol: 'UDP', external_port: 3074, external_port_end: null, internal_ip: '192.168.2.40', internal_port: 3074, description: null, origin: 'upnp', device_id: null, device_label: null },
  ],
  services: [
    { device_id: 9, port: 23, first_seen_ms: 1, last_seen_ms: 1, banner: null, service: 'Telnet', risk: 'high', advice: 'Turn it off.', device_label: 'Garage camera', ip: '192.168.2.30' },
    { device_id: 5, port: 445, first_seen_ms: 1, last_seen_ms: 1, banner: null, service: 'SMB', risk: 'high', advice: 'x', device_label: 'TrueNAS', ip: '192.168.2.15' },
  ],
  findings: [{ severity: 'warning', title: 'Telnet (23) is open on Garage camera', advice: 'Turn it off.', device_id: 9 }],
};

describe('Exposure', () => {
  it('shows findings, port forwards and services, and starts a scan', async () => {
    const f = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/exposure/scan') return new Response(JSON.stringify({ started: true }), { status: 202 });
      return new Response(JSON.stringify(summary), { status: 200 });
    });
    render(<MemoryRouter><Exposure /></MemoryRouter>);
    expect(await screen.findByText('Telnet (23) is open on Garage camera')).toBeInTheDocument();
    const internet = screen.getByRole('region', { name: 'Reachable from the internet' });
    expect(within(internet).getByText('TrueNAS')).toBeInTheDocument();
    expect(within(internet).getByText('the device (UPnP)')).toBeInTheDocument();
    expect(within(internet).getByText(/UPnP is on/)).toBeInTheDocument();
    const lan = screen.getByRole('region', { name: 'Open services on the LAN' });
    expect(within(lan).getByText('Garage camera')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Scan now' }));
    await vi.waitFor(() => expect(f).toHaveBeenCalledWith('/api/exposure/scan', expect.anything()));
  });

  it('turns a forward off after confirming, only when Home Hub actions are on', async () => {
    const withUid = { ...summary, forwards: summary.forwards.map((f, i) => ({ ...f, uid: i + 1 })) };
    const calls: { url: string; method: string; body?: unknown }[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url === '/api/admin/hub/changes') return new Response(JSON.stringify({ actions: true, changes: [] }));
      if (url.startsWith('/api/admin/hub/forward/')) {
        calls.push({ url, method, body: JSON.parse(String(init?.body)) });
        return new Response(JSON.stringify({ outcome: 'applied', label: 'Plex 32400/TCP', before: true, after: false, reply: null }));
      }
      return new Response(JSON.stringify(withUid));
    });
    render(<MemoryRouter><Exposure /></MemoryRouter>);
    const internet = await screen.findByRole('region', { name: 'Reachable from the internet' });
    const btn = await within(internet).findByRole('button', { name: 'Turn off the forward on 32400/tcp' });
    fireEvent.click(btn);
    expect(calls).toHaveLength(0);
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent('TrueNAS will no longer be reachable from the internet on 32400/tcp');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Turn off' }));
    await waitFor(() => expect(calls).toContainEqual({ url: '/api/admin/hub/forward/1', method: 'PUT', body: { enabled: false } }));
    expect(await within(internet).findByText(/\(off\)/)).toBeInTheDocument();
    expect(within(internet).getByRole('button', { name: 'Turn on the forward on 32400/tcp' })).toBeInTheDocument();
  });

  it('shows no on/off buttons when Home Hub actions are off', async () => {
    const withUid = { ...summary, forwards: summary.forwards.map((f, i) => ({ ...f, uid: i + 1 })) };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input) === '/api/admin/hub/changes') return new Response(JSON.stringify({ actions: false, changes: [] }));
      return new Response(JSON.stringify(withUid));
    });
    render(<MemoryRouter><Exposure /></MemoryRouter>);
    await screen.findByText('Telnet (23) is open on Garage camera');
    expect(screen.queryByRole('button', { name: /Turn off the forward/ })).toBeNull();
  });
});
