import { useMemo, useState } from 'react';
import { api } from '../lib/api';

const btn = 'rounded-md px-2 py-1 text-xs font-medium text-slate-200 ring-1 ring-slate-700 hover:bg-slate-800 disabled:opacity-50';
const field =
  'rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-sm text-slate-100 focus:border-sky-500 focus:outline-none';

const ROOTS: [string, string][] = [
  ['Device info', 'Device/DeviceInfo'],
  ['Fibre', 'Device/Optical/Interfaces'],
  ['Internet (PPP)', 'Device/PPP/Interfaces'],
  ['IP', 'Device/IP/Interfaces'],
  ['Port forwards', 'Device/NAT/PortMappings'],
  ['UPnP', 'Device/UPnP/Device'],
  ['DMZ', 'Device/Services/BellNetworkCfg/AdvancedDMZ'],
  ['Devices', 'Device/Hosts/Hosts'],
];

type Json = unknown;
const isObj = (v: Json): v is Record<string, Json> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** The paths (relative to the root) whose value differs between two reads. */
export function changedPaths(before: Json, after: Json, at = ''): Set<string> {
  const out = new Set<string>();
  const walk = (a: Json, b: Json, p: string) => {
    if (isObj(a) && isObj(b)) {
      for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) walk(a[k], b[k], `${p}/${k}`);
    } else if (Array.isArray(a) && Array.isArray(b)) {
      for (let i = 0; i < Math.max(a.length, b.length); i++) walk(a[i], b[i], `${p}[${i}]`);
    } else if (JSON.stringify(a) !== JSON.stringify(b)) {
      out.add(p);
    }
  };
  walk(before, after, at);
  return out;
}

/** Whether a node or anything under it matches the filter text (keys and values). */
function matches(key: string, v: Json, q: string): boolean {
  if (!q) return true;
  if (key.toLowerCase().includes(q)) return true;
  if (isObj(v)) return Object.entries(v).some(([k, x]) => matches(k, x, q));
  if (Array.isArray(v)) return v.some((x, i) => matches(String(i), x, q));
  return String(v).toLowerCase().includes(q);
}

const label = (v: Json): string => (typeof v === 'string' ? JSON.stringify(v) : String(v));

function Node({ name, value, path, rel, q, changed, onRead, depth }: {
  name: string; value: Json; path: string; rel: string; q: string; changed: Set<string>; onRead: (p: string) => void; depth: number;
}) {
  const [open, setOpen] = useState(depth < 1);
  const container = isObj(value) || Array.isArray(value);
  if (!matches(name, value, q)) return null;
  const expanded = q ? true : open;
  const copy = () => void navigator.clipboard?.writeText(path).catch(() => undefined);
  const dirty = !container && changed.has(rel);
  const entries: [string, Json, string, string][] = isObj(value)
    ? Object.entries(value).map(([k, v]) => [k, v, `${path}/${k}`, `${rel}/${k}`])
    : Array.isArray(value)
      ? value.map((v, i) => {
          const uid = isObj(v) && (typeof v.uid === 'number' || typeof v.uid === 'string') ? v.uid : null;
          return [uid != null ? `uid ${uid}` : `#${i + 1}`, v, uid != null ? `${path}[@uid='${uid}']` : `${path}[${i + 1}]`, `${rel}[${i}]`] as [string, Json, string, string];
        })
      : [];
  return (
    <li>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 py-0.5">
        {container ? (
          <button className="text-left text-slate-200 hover:text-sky-300" onClick={() => setOpen(!open)} aria-expanded={expanded}
            aria-label={`${expanded ? 'Collapse' : 'Expand'} ${name}`}>
            {expanded ? '▾' : '▸'} {name}
            <span className="ml-1 text-[11px] text-slate-500">{Array.isArray(value) ? `${value.length} items` : `${entries.length} fields`}</span>
          </button>
        ) : (
          <>
            <span className="text-slate-400">{name}</span>
            <span className={`break-all font-mono text-xs ${dirty ? 'rounded bg-amber-500/20 px-1 text-amber-200' : 'text-slate-100'}`}>{label(value)}</span>
          </>
        )}
        <button className="text-[11px] text-slate-500 hover:text-sky-300" onClick={copy} aria-label={`Copy path of ${name}`}>copy path</button>
        {container && isObj(value) && depth > 0 && (
          <button className="text-[11px] text-slate-500 hover:text-sky-300" onClick={() => onRead(path)} aria-label={`Read ${name} on its own`}>read this</button>
        )}
      </div>
      {container && expanded && (
        <ul className="ml-3 border-l border-slate-800 pl-2">
          {entries.map(([k, v, p, r]) => <Node key={r} name={k} value={v} path={p} rel={r} q={q} changed={changed} onRead={onRead} depth={depth + 1} />)}
        </ul>
      )}
    </li>
  );
}

/** Admin → Home Hub: browse the Hub's data tree (credentials hidden by the server). Read-only. */
export function HubBrowser() {
  const [path, setPath] = useState('Device/DeviceInfo');
  const [root, setRoot] = useState<{ path: string; value: Json } | null>(null);
  const [prev, setPrev] = useState<Json>(undefined);
  const [q, setQ] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function read(p: string) {
    const target = p.trim();
    if (!target) return;
    setBusy(true);
    setErr(null);
    try {
      const r = await api.exploreHub(target);
      setPrev(root?.path === target ? root.value : undefined);
      setRoot({ path: target, value: r.value });
      setPath(target);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const changed = useMemo(() => (root && prev !== undefined ? changedPaths(prev, root.value) : new Set<string>()), [root, prev]);
  const query = q.trim().toLowerCase();
  const top = root ? root.path.split('/').pop() || root.path : '';

  return (
    <div className="space-y-2" aria-label="Hub data browser">
      <div className="flex flex-wrap gap-1.5">
        {ROOTS.map(([name, p]) => (
          <button key={p} className={btn} disabled={busy} onClick={() => void read(p)}>{name}</button>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <input aria-label="Hub data path" className={`${field} min-w-0 flex-1 font-mono text-xs`} value={path}
          onChange={(e) => setPath(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void read(path)} />
        <button className={btn} disabled={busy} onClick={() => void read(path)}>Read</button>
      </div>
      {err && <p className="text-xs text-rose-300" role="alert">{err}</p>}
      {root && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <input aria-label="Filter the Hub data" placeholder="Filter keys and values" className={`${field} min-w-0 flex-1 text-xs`}
              value={q} onChange={(e) => setQ(e.target.value)} />
            {changed.size > 0 && <span className="text-xs text-amber-200">{changed.size} changed since the last read</span>}
            {prev !== undefined && changed.size === 0 && <span className="text-xs text-slate-500">No change since the last read</span>}
          </div>
          <ul aria-label="Hub data" className="max-h-96 overflow-auto rounded-md bg-slate-950 p-2 text-sm ring-1 ring-slate-800">
            <Node key={root.path} name={top} value={root.value} path={root.path} rel="" q={query} changed={changed} onRead={(p) => void read(p)} depth={0} />
          </ul>
          <p className="text-[11px] text-slate-500">Passwords and keys are hidden. Paths for list items use the item's uid.</p>
        </>
      )}
    </div>
  );
}
