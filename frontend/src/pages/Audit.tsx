import { FormEvent, Fragment, useCallback, useEffect, useState } from 'react';
import { api, AuditData } from '../api';

function qs(params: Record<string, string | number>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== '') p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : '';
}

export default function Audit() {
  const [actor, setActor] = useState('');
  const [action, setAction] = useState('');
  const [limit, setLimit] = useState(50);
  const [page, setPage] = useState(0);
  const [data, setData] = useState<AuditData>({ rows: [], total: 0 });
  const [open, setOpen] = useState<number | null>(null);
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    api.get<AuditData>(`/audit${qs({ actor, action, limit, offset: page * limit })}`)
      .then(setData)
      .catch((e) => setErr(String(e)));
  }, [actor, action, limit, page]);
  useEffect(load, [load]);

  const apply = (e: FormEvent) => { e.preventDefault(); setPage(0); load(); };
  const pages = Math.max(1, Math.ceil(data.total / limit));

  return (
    <div className="page">
      <div className="bar-row">
        <h1>Audit</h1>
        <span className="dim">{data.total} events</span>
        <a className="btn" href={`/api/audit/export${qs({ actor, action, format: 'jsonl' })}`}>export jsonl</a>
        <a className="btn" href={`/api/audit/export${qs({ actor, action, format: 'csv' })}`}>export csv</a>
        {err && <span className="err">{err}</span>}
      </div>
      <form onSubmit={apply} className="bar-row">
        <input value={actor} onChange={(e) => { setActor(e.target.value); setPage(0); }} placeholder="actor" />
        <input value={action} onChange={(e) => { setAction(e.target.value); setPage(0); }} placeholder="action" />
        <select value={limit} onChange={(e) => { setLimit(Number(e.target.value)); setPage(0); }}>
          {[25, 50, 100, 200].map((n) => <option key={n} value={n}>{n}/page</option>)}
        </select>
        <div className="grow" />
        <button className="btn" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>‹ prev</button>
        <span className="dim">{page + 1}/{pages}</span>
        <button className="btn" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>next ›</button>
      </form>
      <table className="table">
        <thead><tr><th>ts</th><th>actor</th><th>action</th><th>subject</th><th /></tr></thead>
        <tbody>
          {data.rows.map((r) => (
            <Fragment key={r.id}>
              <tr className="rowlink" onClick={() => setOpen(open === r.id ? null : r.id)}>
                <td className="mono small">{r.ts}</td>
                <td><span className="badge">{r.actor}</span></td>
                <td>{r.action}</td>
                <td className="mono small break">{r.subject}</td>
                <td className="dim">
                  {/* real button: the row click is a pointer convenience, this is the keyboard path */}
                  <button
                    className="btn link"
                    aria-expanded={open === r.id}
                    onClick={(e) => { e.stopPropagation(); setOpen(open === r.id ? null : r.id); }}
                  >
                    {open === r.id ? '▾' : '▸'}
                  </button>
                </td>
              </tr>
              {open === r.id && (
                <tr>
                  <td colSpan={5}><pre className="payload">{typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload, null, 2)}</pre></td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
