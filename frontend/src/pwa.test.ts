import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// vitest runs from the frontend folder.
const file = (p: string) => readFileSync(resolve(process.cwd(), p), 'utf8');

describe('installable app files', () => {
  it('manifest has the icons, id and shortcuts an installed app needs', () => {
    const m = JSON.parse(file('public/manifest.webmanifest'));
    expect(m).toMatchObject({ id: '/', display: 'standalone', scope: '/', start_url: '/', display_override: ['standalone'] });
    expect(m.icons.some((i: { purpose?: string }) => i.purpose === 'maskable')).toBe(true);
    expect(m.icons.some((i: { type: string }) => i.type === 'image/svg+xml')).toBe(true);
    expect(m.shortcuts.map((s: { url: string }) => s.url)).toEqual(['/devices', '/map', '/dns', '/diagnosis']);
    for (const s of m.shortcuts) expect(s.name.length).toBeGreaterThan(0);
  });

  it('service worker takes its cache names from the build version and never stores API answers', () => {
    const sw = file('public/sw.js');
    expect(sw).toContain("const VERSION = '__VERSION__'");
    expect(sw).toContain("url.pathname.startsWith('/api/')");
    expect(sw).not.toMatch(/put\([^)]*api/i);
  });

  it('page asks for the full screen and has a 180 px home-screen icon', () => {
    const html = file('index.html');
    expect(html).toContain('viewport-fit=cover');
    expect(html).toContain('href="/apple-touch-icon.png"');
  });
});
