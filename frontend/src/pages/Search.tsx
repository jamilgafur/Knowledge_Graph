import { FormEvent, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, FileEntry, SearchResult, Tag } from '../api';
import TagChip from '../components/TagChip';

export default function Search() {
  const [q, setQ] = useState('');
  const [sel, setSel] = useState<string[]>([]);
  const [allTags, setAllTags] = useState<Tag[]>([]);
  const [type, setType] = useState('');
  const [types, setTypes] = useState<string[]>([]);
  const [results, setResults] = useState<SearchResult[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  useEffect(() => {
    api.get<Tag[]>('/tags').then(setAllTags).catch(() => {});
    // Type options derived from the actual file inventory.
    api.get<FileEntry[]>('/files').then((fs) => setTypes([...new Set(fs.map((f) => f.type))].sort())).catch(() => {});
  }, []);

  const toggle = (name: string) =>
    setSel((s) => (s.includes(name) ? s.filter((t) => t !== name) : [...s, name]));

  const run = async (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    setErr('');
    try {
      setResults(await api.post<SearchResult[]>('/search', {
        query: q,
        ...(sel.length ? { tags: sel } : {}),
        ...(type ? { type } : {}),
      }));
    } catch (er) {
      setErr(String(er));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page">
      <div className="bar-row"><h1>Search</h1></div>
      <form onSubmit={run} className="bar-row">
        <input className="grow" value={q} onChange={(e) => setQ(e.target.value)} placeholder="search notes and chunks…" autoFocus />
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">all types</option>
          {types.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <button className="btn primary" type="submit" disabled={busy}>{busy ? '…' : 'search'}</button>
      </form>
      <div className="chips">
        {allTags.map((t) => (
          <TagChip key={t.name} name={t.name} title={t.description}
            onClick={() => toggle(t.name)} />
        ))}
        {sel.length > 0 && <span className="dim">selected: {sel.join(', ')} <button className="btn link" onClick={() => setSel([])}>clear</button></span>}
      </div>
      {sel.map((t) => <span key={t} className="chip chip-on">{t}</span>)}
      {err && <p className="err">{err}</p>}
      <div className="cards">
        {results?.map((r, i) => (
          <Link to={`/notes/${r.note_slug}`} className="card" key={i}>
            <div className="card-title">{r.title} <span className="dim right mono small">{r.score.toFixed(3)}</span></div>
            <div className="card-sum">{r.snippet}</div>
            <div className="dim small mono">{r.path} · page {r.page}</div>
          </Link>
        ))}
        {results && !results.length && <p className="dim">No results.</p>}
      </div>
    </div>
  );
}
