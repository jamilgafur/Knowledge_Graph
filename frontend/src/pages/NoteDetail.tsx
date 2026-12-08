import { FormEvent, ReactNode, useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  acceptValidation, api, drill, NoteDetail as Note, NoteListItem, noteValidation, rejectValidation, Tag,
  Validation, validateNow,
} from '../api';
import TagChip from '../components/TagChip';
import JobProgress from '../components/JobProgress';

// Inline markdown: [[wikilink|label]], `code`, **bold**, *italic*.
// Wikilinks are written as [[title]], while routes are /notes/<slug> — so they resolve
// through the title->slug map the page loads (unresolved targets render as plain text).
function renderInline(text: string, links: Map<string, string>): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /\[\[([^\]|]+)(?:\|([^\]]+))?\]\]|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*\n]+)\*/g;
  let last = 0, k = 0, m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) {
      const target = links.get(m[1].trim().toLowerCase());
      out.push(target
        ? <Link key={k++} className="wiki" to={`/notes/${target}`}>{m[2] ?? m[1]}</Link>
        : <span key={k++} className="wiki" title="no note with this title yet">{m[2] ?? m[1]}</span>);
    }
    else if (m[3] !== undefined) out.push(<code key={k++}>{m[3]}</code>);
    else if (m[4] !== undefined) out.push(<strong key={k++}>{m[4]}</strong>);
    else out.push(<em key={k++}>{m[5]}</em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

// Block-level markdown: headings, fenced code, ul/ol lists, paragraphs.
function Markdown({ text, links }: { text: string; links: Map<string, string> }) {
  const blocks: ReactNode[] = [];
  let list: { ol: boolean; items: string[] } | null = null;
  let code: string[] | null = null;
  const flushList = (key: string) => {
    if (list?.items.length) {
      const items = list.items.map((it, i) => <li key={i}>{renderInline(it, links)}</li>);
      blocks.push(list.ol ? <ol key={key}>{items}</ol> : <ul key={key}>{items}</ul>);
    }
    list = null;
  };
  text.split('\n').forEach((line, i) => {
    if (/^```/.test(line)) {
      if (code) { blocks.push(<pre key={i}><code>{code.join('\n')}</code></pre>); code = null; }
      else { flushList(`l${i}`); code = []; }
      return;
    }
    if (code) { code.push(line); return; }
    const h = /^(#{1,4})\s+(.*)/.exec(line);
    if (h) {
      flushList(`l${i}`);
      const T = `h${h[1].length}` as 'h1' | 'h2' | 'h3' | 'h4';
      blocks.push(<T key={i}>{renderInline(h[2], links)}</T>);
      return;
    }
    const ul = /^\s*[-*•]\s+(.*)/.exec(line);
    const ol = /^\s*\d+[.)]\s+(.*)/.exec(line);
    if (ul || ol) {
      const isOl = !!ol;
      if (!list || list.ol !== isOl) { flushList(`l${i}`); list = { ol: isOl, items: [] }; }
      list.items.push((ul ?? ol)![1]);
      return;
    }
    flushList(`l${i}`);
    if (line.trim()) blocks.push(<p key={i}>{renderInline(line, links)}</p>);
  });
  flushList('end');
  const tailCode = code as string[] | null;
  if (tailCode) blocks.push(<pre key="code"><code>{tailCode.join('\n')}</code></pre>);
  return <div className="md">{blocks}</div>;
}

export default function NoteDetail() {
  const { slug = '' } = useParams();
  const [note, setNote] = useState<Note | null>(null);
  const [links, setLinks] = useState<Map<string, string>>(new Map());
  const [allTags, setAllTags] = useState<Tag[]>([]);
  const [newTag, setNewTag] = useState('');
  const [mkName, setMkName] = useState('');
  const [mkDesc, setMkDesc] = useState('');
  const [jobId, setJobId] = useState('');
  const [drillJob, setDrillJob] = useState('');
  const [copied, setCopied] = useState(false);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [valBusy, setValBusy] = useState(false);
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    api.get<Note>(`/notes/${slug}`).then(setNote).catch((e) => setErr(String(e)));
    api.get<Tag[]>('/tags').then(setAllTags).catch(() => {});
    noteValidation(slug).then(setValidation).catch(() => setValidation(null));
    // wikilinks carry titles; routes need slugs
    api.get<NoteListItem[]>('/notes').then((ns) => {
      const m = new Map<string, string>();
      ns.forEach((n) => { m.set(n.title.toLowerCase(), n.slug); m.set(n.slug.toLowerCase(), n.slug); });
      setLinks(m);
    }).catch(() => {});
  }, [slug]);
  useEffect(load, [load]);

  const addTag = async (e: FormEvent) => {
    e.preventDefault();
    const name = newTag.trim();
    if (!name) return;
    setNewTag('');
    await api.post(`/notes/${slug}/tags`, { name }).catch((er) => setErr(String(er)));
    load();
  };
  const removeTag = async (name: string) => {
    await api.del(`/notes/${slug}/tags/${encodeURIComponent(name)}`).catch((er) => setErr(String(er)));
    load();
  };
  const createTag = async (e: FormEvent) => {
    e.preventDefault();
    if (!mkName.trim()) return;
    const r = await api.post<{ name: string; retag_job_id: string }>('/tags', { name: mkName.trim(), description: mkDesc })
      .catch((er) => { setErr(String(er)); return null; });
    if (r) { setJobId(r.retag_job_id); setMkName(''); setMkDesc(''); }
  };
  const drillNow = async () => {
    const r = await drill([slug]).catch((er) => { setErr(String(er)); return null; });
    if (r) setDrillJob(r.job_id);
  };
  const runValidate = async () => {
    setValBusy(true);
    const r = await validateNow(slug).catch((e) => { setErr(String(e)); return null; });
    setValBusy(false);
    if (r && 'verdict' in r) setValidation(r);
    else if (r) setErr(`validation skipped: ${r.skipped}`);
  };
  const resolveRefinement = async (action: 'accept' | 'reject') => {
    if (!validation) return;
    setValBusy(true);
    const run = action === 'accept' ? acceptValidation(validation.id) : rejectValidation(validation.id);
    await run.catch((e) => setErr(String(e)));
    setValBusy(false);
    load();
  };
  const copyPath = () => {
    if (!note) return;
    navigator.clipboard.writeText(note.source.path).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    });
  };

  if (err && !note) return <div className="page"><p className="err">{err}</p></div>;
  if (!note) return <div className="page"><p className="dim">Loading…</p></div>;

  return (
    <div className="page note-layout">
      <div className="note-main">
        {note.level === 1 && note.parent && (
          <div className="crumb dim small">Part of <Link to={`/notes/${note.parent.slug}`}>{note.parent.title}</Link></div>
        )}
        <div className="bar-row">
          <h1>{note.title}</h1>
          {note.level === 1 && <span className="chip">idea</span>}
          <span className="dim mono right">{note.slug}</span>
          {note.level === 0 && (
            <button className="btn primary" onClick={drillNow} disabled={!!drillJob}>Drill into ideas</button>
          )}
        </div>
        {drillJob && <JobProgress jobId={drillJob} onDone={() => { setDrillJob(''); load(); }} />}
        {note.summary && <p className="summary">{note.summary}</p>}
        <div className="chips">
          {note.tags.map((t) => (
            <TagChip key={t.name} name={t.name} onRemove={() => removeTag(t.name)}
              title={`${t.rationale || 'no rationale'} — confidence ${(t.confidence * 100).toFixed(0)}% — by ${t.actor}`} />
          ))}
          <form onSubmit={addTag} className="inline-form">
            <input list="all-tags" value={newTag} onChange={(e) => setNewTag(e.target.value)} placeholder="+ tag" />
            <datalist id="all-tags">{allTags.map((t) => <option key={t.name} value={t.name} />)}</datalist>
          </form>
        </div>
        {err && <p className="err">{err}</p>}
        <Markdown text={note.body_md} links={links} />
        {!!note.children.length && (
          <section className="panel">
            <h3>Ideas</h3>
            <div className="cards">
              {note.children.map((c) => (
                <Link key={c.slug} to={`/notes/${c.slug}`} className="card">
                  <div className="card-title">{c.title} <span className="chip right">idea</span></div>
                  <div className="card-sum">{c.summary}</div>
                </Link>
              ))}
            </div>
          </section>
        )}
        {!!note.backlinks.length && (
          <section className="panel">
            <h3>Backlinks</h3>
            <ul className="plain">
              {note.backlinks.map((b) => (
                <li key={b.slug}>
                  <Link to={`/notes/${b.slug}`}>{b.title}</Link> <span className="badge">{b.kind}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
      <aside className="note-side">
        <section className="panel">
          <h3>Source</h3>
          <div className="path-row">
            <span className="mono small break">{note.source.path}</span>
            <button onClick={copyPath} className="btn">{copied ? 'copied' : 'copy'}</button>
          </div>
          <dl className="kv">
            <dt>pages</dt><dd>{note.source.page_count}</dd>
            <dt>sha256</dt><dd className="mono small" title={note.source.sha256}>{note.source.sha256.slice(0, 16)}…</dd>
          </dl>
        </section>
        <section className="panel">
          <div className="bar-row">
            <h3>Validation</h3>
            {validation?.verdict && (
              <span className={`chip ${validation.verdict === 'validated' ? 'chip-ok' : validation.verdict === 'refuted' ? 'chip-bad' : 'chip-warn'}`}>
                {validation.verdict}
              </span>
            )}
          </div>
          {!validation?.verdict && <p className="dim small">Not validated against its source yet.</p>}
          {validation?.issues.map((i, idx) => (
            <div className="rel" key={idx}>
              <span className="badge">{i.problem}</span>
              <span className="small">{i.statement}</span>
              {i.evidence && <span className="dim small clamp2" title={i.evidence}>“{i.evidence}”</span>}
            </div>
          ))}
          {validation?.status === 'proposed' && validation.refined_summary && (
            <div className="refine-proposal">
              <div className="dim small">refined summary (staged — source-supported statements only)</div>
              <p>{validation.refined_summary}</p>
              <button className="btn primary" disabled={valBusy} onClick={() => resolveRefinement('accept')}>
                apply
              </button>{' '}
              <button className="btn" disabled={valBusy} onClick={() => resolveRefinement('reject')}>
                dismiss
              </button>
            </div>
          )}
          <button className="btn" disabled={valBusy} onClick={runValidate}>
            {validation?.verdict ? 're-validate' : 'validate now'}
          </button>
        </section>
        <section className="panel">
          <h3>New tag</h3>
          <form onSubmit={createTag} className="stack">
            <input value={mkName} onChange={(e) => setMkName(e.target.value)} placeholder="name" />
            <input value={mkDesc} onChange={(e) => setMkDesc(e.target.value)} placeholder="description" />
            <button className="btn primary" type="submit">create & retag</button>
          </form>
          {jobId && <JobProgress jobId={jobId} onDone={() => { setJobId(''); load(); }} />}
        </section>
      </aside>
    </div>
  );
}
