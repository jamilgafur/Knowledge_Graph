import { FormEvent, ReactNode, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, FileEntry, SearchResult, Tag } from '../api';
import TagChip from '../components/TagChip';

// Query terms highlighted inside snippets (ragflow search-highlight pattern).
function highlight(text: string, terms: string[]): ReactNode[] {
  if (!terms.length) return [text];
  const re = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&')).join('|')})`, 'gi');
  const out: ReactNode[] = [];
  let last = 0, k = 0, m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(<mark key={k++}>{m[0]}</mark>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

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

  const terms = useMemo(() => q.toLowerCase().split(/\s+/).filter((t) => t.length > 1), [q]);
  const topScore = useMemo(() => Math.max(...(results ?? []).map((r) => r.score), 1e-9), [results]);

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
            on={sel.includes(t.name)} onClick={() => toggle(t.name)} />
        ))}
        {sel.length > 0 && <span className="dim">selected: {sel.join(', ')} <button className="btn link" onClick={() => setSel([])}>clear</button></span>}
      </div>
      {err && <p className="err">{err}</p>}
      <div className="cards">
        {results?.map((r, i) => (
          <Link to={`/notes/${r.note_slug}`} className="card" key={i} title={r.snippet}>
            <div className="card-title">
              {r.title}
              {/* the number lives in the tooltip — the eye reads the bar */}
              <span className="right score-bar" title={`relevance ${r.score.toFixed(3)}`}>
                <i style={{ width: `${Math.max(6, Math.round((r.score / topScore) * 100))}%` }} />
              </span>
            </div>
            <div className="card-sum clamp2">{highlight(r.snippet, terms)}</div>
            <div className="bar-row">
              {r.signals.map((s) => (
                <span key={s} className={`sig sig-${s}`}>{s}</span>
              ))}
              <span className="dim small mono right">{r.path.split('/').pop()} · p{r.page}</span>
            </div>
          </Link>
        ))}
        {results && !results.length && <p className="dim">No results.</p>}
      </div>
    </div>
  );
}
