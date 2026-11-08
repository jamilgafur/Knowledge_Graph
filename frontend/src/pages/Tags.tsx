import { FormEvent, useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, Proposal, Tag } from '../api';
import JobProgress from '../components/JobProgress';

export default function Tags() {
  const [tags, setTags] = useState<Tag[]>([]);
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [name, setName] = useState('');
  const [desc, setDesc] = useState('');
  const [edit, setEdit] = useState<{ name: string; desc: string } | null>(null);
  const [jobId, setJobId] = useState('');
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    api.get<Tag[]>('/tags').then(setTags).catch((e) => setErr(String(e)));
    api.get<Proposal[]>('/tags/proposals').then(setProposals).catch(() => setProposals([]));
  }, []);
  useEffect(load, [load]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    const r = await api.post<{ name: string; retag_job_id: string }>('/tags', { name: name.trim(), description: desc })
      .catch((er) => { setErr(String(er)); return null; });
    if (r) { setJobId(r.retag_job_id); setName(''); setDesc(''); }
  };

  const saveEdit = async () => {
    if (!edit) return;
    const r = await api.put<{ name: string; retag_job_id: string }>(`/tags/${encodeURIComponent(edit.name)}`, { description: edit.desc })
      .catch((er) => { setErr(String(er)); return null; });
    if (r) setJobId(r.retag_job_id);
    setEdit(null);
    load();
  };

  const drop = async (n: string) => {
    if (!window.confirm(`Delete tag "${n}"?`)) return;
    await api.del(`/tags/${encodeURIComponent(n)}`).catch((er) => setErr(String(er)));
    load();
  };

  const decide = async (p: Proposal, verdict: 'accept' | 'reject') => {
    await api.post(`/tags/proposals/${encodeURIComponent(p.note_slug)}/${encodeURIComponent(p.name)}/${verdict}`, {})
      .catch((er) => setErr(String(er)));
    load();
  };

  return (
    <div className="page">
      <div className="bar-row"><h1>Tags</h1>{err && <span className="err">{err}</span>}</div>
      <form onSubmit={submit} className="bar-row">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="new tag name" />
        <input className="grow" value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="description" />
        <button className="btn primary" type="submit">create & retag</button>
      </form>
      {jobId && <JobProgress jobId={jobId} onDone={() => { setJobId(''); load(); }} />}
      <table className="table">
        <thead>
          <tr><th>name</th><th>description</th><th>by</th><th className="num">notes</th><th className="num">pending</th><th /></tr>
        </thead>
        <tbody>
          {tags.map((t) => (
            <tr key={t.name}>
              <td><span className="chip">{t.name}</span></td>
              <td>
                {edit?.name === t.name
                  ? <input value={edit.desc} onChange={(e) => setEdit({ ...edit, desc: e.target.value })} autoFocus />
                  : <span className="dim">{t.description}</span>}
              </td>
              <td><span className={`badge ${t.created_by}`}>{t.created_by}</span></td>
              <td className="num">{t.note_count}</td>
              <td className="num">{t.pending_count}</td>
              <td className="num">
                {edit?.name === t.name
                  ? <><button className="btn primary" onClick={saveEdit}>save</button> <button className="btn" onClick={() => setEdit(null)}>cancel</button></>
                  : <><button className="btn" onClick={() => setEdit({ name: t.name, desc: t.description })}>edit</button> <button className="btn danger" onClick={() => drop(t.name)}>×</button></>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <section className="panel">
        <h3>Pending proposals</h3>
        {!proposals.length && <p className="dim">None.</p>}
        {proposals.map((p, i) => (
          <div className="bar-row" key={`${p.note_slug}:${p.name}:${i}`}>
            <Link to={`/notes/${p.note_slug}`}>{p.note_slug}</Link>
            <span className="chip">{p.name}</span>
            {p.confidence !== undefined && <span className="dim small">{(p.confidence * 100).toFixed(0)}%</span>}
            {p.rationale && <span className="dim small grow">{p.rationale}</span>}
            <button className="btn primary" onClick={() => decide(p, 'accept')}>accept</button>
            <button className="btn" onClick={() => decide(p, 'reject')}>reject</button>
          </div>
        ))}
      </section>
    </div>
  );
}
