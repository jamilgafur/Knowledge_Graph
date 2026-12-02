import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, drill, NoteListItem, Stats } from '../api';
import TagChip from '../components/TagChip';
import JobProgress from '../components/JobProgress';

export default function Notes() {
  const [notes, setNotes] = useState<NoteListItem[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [drillJob, setDrillJob] = useState('');
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    api.get<NoteListItem[]>('/notes').then(setNotes).catch((e) => setErr(String(e)));
    api.get<Stats>('/stats').then(setStats).catch(() => {});
  }, []);
  useEffect(load, [load]);

  const toggleSel = (slug: string) =>
    setSel((s) => {
      const n = new Set(s);
      if (n.has(slug)) n.delete(slug); else n.add(slug);
      return n;
    });

  const runDrill = async () => {
    const r = await drill([...sel]).catch((e) => { setErr(String(e)); return null; });
    if (r) setDrillJob(r.job_id);
  };

  const ideas = notes.filter((n) => n.level === 1).length;

  return (
    <div className="page">
      {stats && (
        <div className="stats">
          {Object.entries(stats).map(([k, v]) => (
            <div className="stat" key={k}>
              <div className="stat-v">{v}</div>
              <div className="stat-k">{k.replace('_', ' ')}</div>
            </div>
          ))}
          <div className="stat">
            <div className="stat-v">{ideas}</div>
            <div className="stat-k">ideas</div>
          </div>
        </div>
      )}
      <div className="bar-row">
        <h1>Notes</h1>
        <span className="dim">{notes.length}</span>
        <button className="btn primary" disabled={!sel.size || !!drillJob} onClick={runDrill}>
          Drill selected ({sel.size})
        </button>
        {err && <span className="err">{err}</span>}
      </div>
      {drillJob && <JobProgress jobId={drillJob} onDone={() => { setDrillJob(''); setSel(new Set()); load(); }} />}
      <div className="cards">
        {notes.map((n) => (
          <Link to={`/notes/${n.slug}`} className="card" key={n.slug}
            style={n.level === 1 ? { marginLeft: 22, borderLeft: '2px solid var(--border)' } : undefined}>
            <div className="card-title">
              {n.level === 0 && (
                <input type="checkbox" className="nsel" checked={sel.has(n.slug)}
                  onClick={(e) => e.stopPropagation()}
                  onChange={() => toggleSel(n.slug)} />
              )}
              {n.title}
              {n.level === 1 && <span className="chip">idea</span>}
              {n.level === 1 && n.parent && <span className="dim small right">↳ {n.parent}</span>}
            </div>
            <div className="card-sum clamp2" title={n.summary}>{n.summary}</div>
            <div className="chips">
              {n.tags.map((t) => <TagChip key={t} name={t} />)}
              <span className="dim right">{n.created_at?.slice(0, 10)}</span>
            </div>
          </Link>
        ))}
        {!notes.length && !err && <p className="dim">No notes yet — index some files first.</p>}
      </div>
    </div>
  );
}
