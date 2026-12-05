import { useEffect, useMemo, useState } from 'react';
import { api, type DeviceRow, type HubChange, type HubChanges } from '../lib/api';
import { fmtAgo } from '../lib/format';
import { ConfirmDialog, type Confirm } from './ConfirmDialog';

const btn = 'rounded-md px-2.5 py-1 text-xs font-medium disabled:opacity-50';
const field =
  'rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-sm text-slate-100 focus:border-sky-500 focus:outline-none';

const OUTCOME: Record<HubChange['outcome'], string> = {
  applied: 'done',
  not_applied: 'the Hub said yes but did not change it',
  refused: 'the Hub refused it',
  unchanged: 'already set',
};
const show = (v: HubChange['before']) => (v === true ? 'on' : v === false || v == null ? 'off' : String(v));

/** Admin → Home Hub: switch UPnP and the DMZ host on the Hub, each after a confirmation. */
export function HubSettings() {
  const [data, setData] = useState<HubChanges | null>(null);
  const [upnp, setUpnp] = useState<boolean | null>(null);
  const [dmz, setDmz] = useState<string | null>(null);
  const [known, setKnown] = useState(false);
  const [devices, setDevices] = useState<DeviceRow[]>([]);
  const [pick, setPick] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [ask, setAsk] = useState<Confirm | null>(null);

  useEffect(() => {
    api.hubChanges().then((d) => (Array.isArray(d?.changes) ? setData(d) : undefined), () => undefined);
    api.exposure().then((e) => {
      setUpnp(e?.hub?.upnp_enabled ?? null);
      setDmz(e?.hub?.dmz_host ?? null);
      setKnown(!!e?.hub?.dmz_known);
    }, () => undefined);
    api.devices().then((r) => setDevices(Array.isArray(r?.devices) ? r.devices : []), () => undefined);
  }, []);

  const lan = useMemo(
    () => devices.filter((d) => d.merged_into == null && d.last_ip).sort((a, b) => a.label.localeCompare(b.label)),
    [devices],
  );
  if (!data) return null;

  async function run(call: () => Promise<HubChange>) {
    setBusy(true);
    setErr(null);
    setNote(null);
    try {
      const c = await call();
      if (c.setting === 'upnp' && c.outcome === 'applied') setUpnp(c.after === true);
      if (c.setting === 'dmz' && c.outcome === 'applied') setDmz(typeof c.after === 'string' ? c.after : null);
      setNote(`${c.label}: ${OUTCOME[c.outcome]}${c.reply && c.outcome !== 'applied' ? ` (${c.reply})` : ''}.`);
      setData(await api.hubChanges());
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const setUpnpOn = (on: boolean) =>
    setAsk({
      title: on ? 'Turn UPnP on?' : 'Turn UPnP off?',
      body: on ? (
        <p>Devices on your network will be able to open ports to the internet by themselves.</p>
      ) : (
        <p>Devices can no longer open ports automatically. Forwards they already made may stop working.</p>
      ),
      confirmLabel: on ? 'Turn UPnP on' : 'Turn UPnP off',
      danger: on,
      run: () => run(() => api.setHubUpnp(on)),
    });

  const dmzOn = () => {
    const d = lan.find((x) => String(x.id) === pick);
    if (!d?.last_ip) return;
    setAsk({
      title: `Put ${d.label} in the DMZ?`,
      body: (
        <p>
          {d.label} ({d.last_ip}) will be reachable from the internet on every port, with nothing in front of it. Only do this
          for a device you keep up to date and trust.
        </p>
      ),
      confirmLabel: 'Turn DMZ on',
      danger: true,
      run: () => run(() => api.setHubDmz(true, d.last_ip!)),
    });
  };
  const dmzOff = () =>
    setAsk({
      title: 'Turn the DMZ off?',
      body: <p>{dmz} will no longer be reachable from the internet on every port.</p>,
      confirmLabel: 'Turn DMZ off',
      run: () => run(() => api.setHubDmz(false)),
    });

  return (
    <section className="space-y-2 border-t border-slate-800 pt-3" aria-label="Hub settings">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-400">Change settings</h3>
      {!data.actions ? (
        <p className="text-xs text-slate-500">
          Off. Turn on "Home Hub actions (change settings)" under Integrations in the settings above to switch UPnP and the DMZ from here.
        </p>
      ) : (
        <>
          <label className="flex items-center gap-2 text-sm text-slate-200">
            <input type="checkbox" checked={upnp === true} disabled={busy || upnp == null} onChange={(e) => setUpnpOn(e.target.checked)} />
            UPnP {upnp == null ? '(not read yet: run a scan on the Exposure page)' : upnp ? 'on' : 'off'}
          </label>
          {known ? (
            dmz ? (
              <div className="flex flex-wrap items-center gap-2 text-sm text-slate-200">
                <span className="text-rose-300">DMZ on → {dmz}</span>
                <button className={`${btn} text-slate-200 ring-1 ring-slate-700 hover:bg-slate-800`} disabled={busy} onClick={dmzOff}>
                  Turn DMZ off
                </button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 text-sm text-slate-200">
                <span>DMZ off</span>
                <select aria-label="DMZ device" className={field} value={pick} onChange={(e) => setPick(e.target.value)}>
                  <option value="">Choose a device…</option>
                  {lan.map((d) => <option key={d.id} value={d.id}>{d.label} ({d.last_ip})</option>)}
                </select>
                <button className={`${btn} text-rose-300 ring-1 ring-slate-700 hover:bg-slate-800`} disabled={busy || !pick} onClick={dmzOn}>
                  Turn DMZ on
                </button>
              </div>
            )
          ) : (
            <p className="text-xs text-slate-500">This Hub did not report a DMZ setting (run a scan on the Exposure page).</p>
          )}
          {note && <p className="text-xs text-emerald-300" role="status">{note}</p>}
        </>
      )}
      {err && <p className="text-xs text-rose-300" role="alert">{err}</p>}
      {data.changes.length > 0 && (
        <ul aria-label="Changes to the Hub" className="space-y-0.5 text-xs text-slate-400">
          {data.changes.slice(0, 6).map((c) => (
            <li key={`${c.ts_ms}-${c.setting}`}>
              {fmtAgo(c.ts_ms, Date.now())}: {c.label} {show(c.before)} to {show(c.after)}, {OUTCOME[c.outcome]}
              {c.reply && c.outcome !== 'applied' ? ` (${c.reply})` : ''}.
              {c.path && <span className="font-mono text-[10px] text-slate-500"> via {c.path}</span>}
            </li>
          ))}
        </ul>
      )}
      {ask && <ConfirmDialog confirm={ask} onClose={() => setAsk(null)} />}
    </section>
  );
}
