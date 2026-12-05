import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubBrowser, changedPaths } from './HubBrowser';

afterEach(() => vi.restoreAllMocks());

const FORWARDS = [
  { uid: 1, Enable: true, Protocol: 'TCP', ExternalPort: 32400, Description: 'Plex' },
  { uid: 2, Enable: true, Protocol: 'UDP', ExternalPort: 3074, Description: 'Xbox (3074) UPnP' },
];

function mock(values: unknown[], urls: string[] = []) {
  let i = 0;
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
    const body = JSON.parse(String(init?.body ?? '{}'));
    urls.push(body.xpath);
    const value = values[Math.min(i++, values.length - 1)];
    if (value instanceof Error) return new Response(JSON.stringify({ detail: value.message }), { status: 422 });
    return new Response(JSON.stringify({ xpath: body.xpath, value }));
  });
}

describe('changedPaths', () => {
  it('lists the leaves that differ, in objects and lists', () => {
    const a = { A: 1, B: { C: 'x' }, L: [{ n: 1 }, { n: 2 }] };
    const b = { A: 1, B: { C: 'y' }, L: [{ n: 1 }, { n: 3 }], D: true };
    expect([...changedPaths(a, b)].sort()).toEqual(['/B/C', '/D', '/L[1]/n']);
    expect(changedPaths(a, a).size).toBe(0);
  });
});

describe('HubBrowser', () => {
  it('reads a quick path and shows the data as an expandable tree with list uids', async () => {
    const urls: string[] = [];
    mock([FORWARDS], urls);
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'Port forwards' }));
    const tree = await screen.findByRole('list', { name: 'Hub data' });
    expect(urls).toEqual(['Device/NAT/PortMappings']);
    expect(within(tree).getByText(/uid 1/)).toBeInTheDocument();
    expect(within(tree).queryByText('"Plex"')).toBeNull(); // collapsed
    fireEvent.click(within(tree).getByRole('button', { name: 'Expand uid 1' }));
    expect(within(tree).getByText('"Plex"')).toBeInTheDocument();
    expect(within(tree).getByText('32400')).toBeInTheDocument();
  });

  it('filters keys and values and opens what matches', async () => {
    mock([FORWARDS]);
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'Port forwards' }));
    await screen.findByRole('list', { name: 'Hub data' });
    fireEvent.change(screen.getByLabelText('Filter the Hub data'), { target: { value: 'xbox' } });
    const tree = screen.getByRole('list', { name: 'Hub data' });
    expect(within(tree).getByText('"Xbox (3074) UPnP"')).toBeInTheDocument();
    expect(within(tree).queryByText(/uid 1/)).toBeNull();
  });

  it('copies the path of a node, using the uid for list items', async () => {
    mock([FORWARDS]);
    const write = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: write }, configurable: true });
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'Port forwards' }));
    await screen.findByRole('list', { name: 'Hub data' });
    fireEvent.click(screen.getByRole('button', { name: 'Copy path of uid 1' }));
    expect(write).toHaveBeenCalledWith("Device/NAT/PortMappings[@uid='1']");
  });

  it('reads a nested object on its own', async () => {
    const urls: string[] = [];
    mock([{ Status: 'Up', Stats: { ErrorsReceived: '3' } }, { ErrorsReceived: '3' }], urls);
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'Fibre' }));
    await screen.findByRole('list', { name: 'Hub data' });
    fireEvent.click(screen.getByRole('button', { name: 'Read Stats on its own' }));
    await waitFor(() => expect(urls).toEqual(['Device/Optical/Interfaces', 'Device/Optical/Interfaces/Stats']));
    expect((screen.getByLabelText('Hub data path') as HTMLInputElement).value).toBe('Device/Optical/Interfaces/Stats');
  });

  it('highlights what changed since the last read of the same path', async () => {
    mock([{ UpTime: 100, Model: 'x' }, { UpTime: 160, Model: 'x' }]);
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'Device info' }));
    await screen.findByRole('list', { name: 'Hub data' });
    fireEvent.click(screen.getByRole('button', { name: 'Read' }));
    expect(await screen.findByText('1 changed since the last read')).toBeInTheDocument();
  });

  it('says why a read failed', async () => {
    mock([new Error('NetWatch could not read that path')]);
    render(<HubBrowser />);
    fireEvent.click(screen.getByRole('button', { name: 'UPnP' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('could not read');
  });
});
