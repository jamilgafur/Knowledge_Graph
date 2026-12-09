import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, Community, consolidateNow, GraphData, Neighborhood, NoteListItem, PathResult, Stats } from '../api';
import GraphCanvas from '../components/GraphCanvas';
import JobProgress from '../components/JobProgress';

// Two families of views: the interactive whole-graph canvas ("Graph" — pan/zoom, drag, filter,
// the cure for the old hairball), and four readable answer views — community map, typed
// relation lists, the note outline tree, and a small radial ego graph per note.
const TABS = ['Graph', 'Communities', 'Neighborhood', 'Outline', 'Local graph'] as const;
type Tab = (typeof TABS)[number];

// link kinds the system computes (wholesale-rebuilt) — anything else is a typed relation
const BASE_KINDS = new Set(['link', 'similar', 'related', 'used-together', 'guessed']);
const RING_R = [0, 150, 270]; // ego-graph ring radius per hop
const EGO_CAP = 24; // beyond this the ego net is the old hairball again
const REL_RE = /^- (.+?) —\[(.+?) ([\d.]+)\]→ (.*)$/;

export default function MapPage() {
  const [tab, setTab] = useState<Tab>('Graph');
  const [notes, setNotes] = useState<NoteListItem[]>([]);
  const [communities, setCommunities] = useState<Community[]>([]);
  const [graph, setGraph] = useState<GraphData | null>(null);
  const [sel, setSel] = useState('');
  const [hops, setHops] = useState(2);
  const [hood, setHood] = useState<Neighborhood | null>(null);
  const [pa, setPa] = useState('');
  const [pb, setPb] = useState('');
  const [path, setPath] = useState<PathResult | null>(null);
  const [consJob, setConsJob] = useState('');
  const [stats, setStats] = useState<Stats | null>(null);
  const [err, setErr] = useState('');

  const loadCommunities = () => {
    api
      .get<{ communities: Community[] }>('/domain')
      .then((d) => setCommunities(d.communities || []))
      .catch(() => {});
  };

  useEffect(() => {
    api
      .get<NoteListItem[]>('/notes')
      .then((ns) => {
        setNotes(ns);
        const first = ns.find((n) => n.level === 0)?.slug || ns[0]?.slug || '';
        setSel((s) => s || first);
        setPa((s) => s || first);
        // second note by default so "find path" works before any pick
        setPb((s) => s || ns.find((n) => n.slug !== first)?.slug || first);
      })
      .catch((e) => setErr(String(e)));
    loadCommunities();
    api.get<GraphData>('/graph').then(setGraph).catch(() => {});
    api.get<Stats>('/stats').then(setStats).catch(() => {});
  }, []);

  useEffect(() => {
    if (!sel) return;
    api
      .get<Neighborhood>(`/notes/${encodeURIComponent(sel)}/neighborhood?hops=${hops}`)
      .then(setHood)
      .catch((e) => setErr(String(e)));
  }, [sel, hops]);

  const titleOf = (slug: string) => notes.find((n) => n.slug === slug)?.title ?? slug;
  const focusNote = (slug: string) => {
    setSel(slug);
    setTab('Neighborhood');
  };

  const communityOf = new Map<string, string>();
  communities.forEach((c) => c.members.forEach((m) => communityOf.set(m, c.label)));

  // typed relations touching a community's members — shows intra- and cross-community links
  const typedFrom = (members: string[]) =>
    (graph?.links ?? []).filter((l) => members.includes(l.source) && !BASE_KINDS.has(l.kind));

  const findPath = () => {
    if (!pa || !pb) return;
    setPath(null);
    api
      .get<PathResult>(`/notes/${encodeURIComponent(pa)}/path?to=${encodeURIComponent(pb)}&max_hops=4`)
      .then(setPath)
      .catch((e) => setErr(String(e)));
  };

  return (
    <div className="page">
      <div className="bar-row">
        <h1>Map</h1>
        <select value={tab} onChange={(e) => setTab(e.target.value as Tab)} title="view">
          {TABS.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        {err && <span className="err">{err}</span>}
      </div>

      {stats && (
        <div className="stats">
          <div className="stat"><div className="stat-v">{stats.notes}</div><div className="stat-k">notes</div></div>
          <div className="stat"><div className="stat-v">{stats.edges}</div><div className="stat-k">relations</div></div>
          <div className="stat"><div className="stat-v">{communities.length}</div><div className="stat-k">communities</div></div>
          <div className="stat"><div className="stat-v">{stats.tags}</div><div className="stat-k">tags</div></div>
        </div>
      )}

      {tab === 'Graph' && (
        <div className="graph-layout">
          <GraphCanvas graph={graph} communities={communities} selected={sel} onSelect={setSel} />
          <aside className="panel graph-side">
            {sel ? (
              <>
                <h3>{titleOf(sel)}</h3>
                {(() => {
                  const n = graph?.nodes.find((x) => x.id === sel);
                  return n ? (
                    <>
                      <div className="chips">
                        {n.tags.map((t) => (
                          <span className="chip" key={t}>{t}</span>
                        ))}
                      </div>
                      <dl className="kv">
                        <dt>relations</dt>
                        <dd>{n.degree}</dd>
                        <dt>type</dt>
                        <dd>{n.level === 1 ? 'idea' : 'document'}</dd>
                        {n.date && (<><dt>date</dt><dd>{n.date}</dd></>)}
                        {n.validation && (<><dt>validation</dt><dd>{n.validation}</dd></>)}
                      </dl>
                    </>
                  ) : null;
                })()}
                <div className="stack">
                  <Link className="btn" to={`/notes/${sel}`}>open note</Link>
                  <button className="btn" onClick={() => focusNote(sel)}>show neighborhood</button>
                </div>
              </>
            ) : (
              <p className="dim small">
                Click a node to inspect it. Drag the background to pan, scroll to zoom, drag
                nodes apart, hover to spotlight one neighborhood.
              </p>
            )}
          </aside>
        </div>
      )}

      {tab === 'Communities' && (
        <div className="cards">
          {communities.map((c) => (
            <div className="card" key={c.label}>
              <div className="card-title">
                {c.label}
                <span className="chip">{c.size} notes</span>
              </div>
              {c.summary && <div className="card-sum">{c.summary}</div>}
              <div className="chips">
                {c.members.map((m) => (
                  <button key={m} className="chip chip-link" onClick={() => focusNote(m)}>
                    {titleOf(m)}
                  </button>
                ))}
              </div>
              {typedFrom(c.members).map((l) => (
                <div className="rel" key={`${l.source}-${l.target}-${l.kind}`}>
                  <button className="btn link" onClick={() => focusNote(l.source)}>
                    {titleOf(l.source)}
                  </button>
                  <span className="badge">
                    {l.kind} {l.weight.toFixed(2)}
                  </span>
                  <span>→</span>
                  <button className="btn link" onClick={() => focusNote(l.target)}>
                    {titleOf(l.target)}
                  </button>
                  {communityOf.get(l.target) && communityOf.get(l.target) !== c.label && (
                    <span className="dim small">in {communityOf.get(l.target)}</span>
                  )}
                </div>
              ))}
            </div>
          ))}
          {!communities.length && (
            <div className="dim">
              <p>
                No communities yet — run a consolidation pass (it clusters notes and writes a
                summary per cluster) or wait for the daily one.
              </p>
              <button
                className="btn primary"
                disabled={!!consJob}
                onClick={() =>
                  consolidateNow()
                    .then((r) => setConsJob(r.job_id))
                    .catch((e) => setErr(String(e)))
                }
              >
                run consolidation
              </button>
              {consJob && <JobProgress jobId={consJob} onDone={() => { setConsJob(''); loadCommunities(); }} />}
            </div>
          )}
        </div>
      )}

      {tab === 'Neighborhood' && (
        <div className="stack" style={{ maxWidth: 860 }}>
          <div className="bar-row">
            <select value={sel} onChange={(e) => setSel(e.target.value)} title="center note">
              {notes.map((n) => (
                <option key={n.slug} value={n.slug}>
                  {n.title}
                </option>
              ))}
            </select>
            <label className="check">
              hops
              <select value={hops} onChange={(e) => setHops(Number(e.target.value))}>
                {[1, 2, 3].map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
            </label>
            <span className="dim small">
              {hood ? `${hood.nodes.length} notes · ${hood.edge_count} relations` : 'loading…'}
            </span>
          </div>
          <div>
            {hood?.triplets.split('\n').map((line, i) => {
              const m = line.match(REL_RE);
              if (m)
                return (
                  <div className="rel" key={i}>
                    <span>{m[1]}</span>
                    <span className="badge">
                      {m[2]} {m[3]}
                    </span>
                    <span>→ {m[4]}</span>
                  </div>
                );
              if (line.trim().startsWith('>'))
                return (
                  <div className="quote dim small" key={i}>
                    {line.trim()}
                  </div>
                );
              return line.trim() ? <div key={i}>{line}</div> : null;
            })}
            {hood && !hood.triplets && <p className="dim">No relations within {hops} hop(s) of this note.</p>}
          </div>

          <h2>Path between two notes</h2>
          <div className="form inline">
            <select value={pa} onChange={(e) => setPa(e.target.value)}>
              {notes.map((n) => (
                <option key={n.slug} value={n.slug}>
                  {n.title}
                </option>
              ))}
            </select>
            <select value={pb} onChange={(e) => setPb(e.target.value)}>
              {notes.map((n) => (
                <option key={n.slug} value={n.slug}>
                  {n.title}
                </option>
              ))}
            </select>
            <button className="btn" onClick={findPath}>
              find path
            </button>
          </div>
          {path && (
            <div>
              {!path.steps.length && <p className="dim">No path found within 4 hops.</p>}
              {path.steps.map((s, i) => (
                <div className="rel" key={s.slug}>
                  {i > 0 && (
                    <span className="badge">
                      via {s.via ?? '?'} {s.weight != null ? s.weight.toFixed(2) : ''}
                    </span>
                  )}
                  <Link to={`/notes/${s.slug}`}>{s.title}</Link>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === 'Outline' && (
        <div className="stack" style={{ maxWidth: 860 }}>
          {notes
            .filter((n) => n.level === 0)
            .map((d) => {
              const kids = notes.filter((n) => n.parent === d.slug);
              return (
                <details className="tree-doc" key={d.slug} open>
                  <summary>
                    {d.title}
                    <Link className="btn link right" to={`/notes/${d.slug}`}>
                      open
                    </Link>
                  </summary>
                  <div className="dim small clamp2" title={d.summary}>{d.summary}</div>
                  {kids.map((k) => (
                    <div className="tree-kid" key={k.slug}>
                      <Link to={`/notes/${k.slug}`}>{k.title}</Link>
                      <div className="dim small clamp2" title={k.summary}>{k.summary}</div>
                    </div>
                  ))}
                </details>
              );
            })}
          {!notes.length && <p className="dim">No notes yet — index some files first.</p>}
        </div>
      )}

      {tab === 'Local graph' && <EgoGraph hood={hood} graph={graph} onPick={setSel} />}
    </div>
  );
}

// Radial ego graph: the selected note at the center, one ring per hop. Deterministic
// layout (no physics) so the same neighborhood always reads the same way.
function EgoGraph({
  hood,
  graph,
  onPick,
}: {
  hood: Neighborhood | null;
  graph: GraphData | null;
  onPick: (slug: string) => void;
}) {
  // only positioned rings exist (RING_R has 3 slots); hop-3 nodes stay in the Neighborhood list
  const nodes = (hood?.nodes ?? []).filter((n) => n.hops <= 2).slice(0, EGO_CAP);
  const pos = new Map<string, { x: number; y: number }>();
  [0, 1, 2].forEach((h) => {
    const ring = nodes.filter((n) => n.hops === h);
    ring.forEach((n, i) => {
      const a = (2 * Math.PI * i) / Math.max(ring.length, 1) - Math.PI / 2 + h * 0.4;
      pos.set(n.slug, {
        x: 320 + RING_R[h] * Math.cos(a),
        y: 260 + RING_R[h] * Math.sin(a) * 0.7,
      });
    });
  });
  const edges = (graph?.links ?? []).filter((l) => pos.has(l.source) && pos.has(l.target));

  return (
    <div className="ego">
      {!hood && <p className="dim">loading…</p>}
      {hood && (
        <svg viewBox="0 0 640 520">
          {edges.map((l, i) => {
            const a = pos.get(l.source)!;
            const b = pos.get(l.target)!;
            const typed = !BASE_KINDS.has(l.kind);
            return (
              <line
                key={i}
                x1={a.x}
                y1={a.y}
                x2={b.x}
                y2={b.y}
                stroke={typed ? '#e0af68' : 'rgba(122,165,255,0.35)'}
                strokeWidth={typed ? 1.8 : 1}
              >
                <title>{`${l.kind} ${l.weight.toFixed(2)}`}</title>
              </line>
            );
          })}
          {nodes.map((n) => {
            const p = pos.get(n.slug)!;
            const center = n.hops === 0;
            return (
              <g key={n.slug} className="en" onClick={() => onPick(n.slug)}>
                {/* transparent hit area: clicking the label (or the gap under the node) recenters too */}
                <rect x={p.x - 64} y={p.y - 16} width={128} height={46} fill="transparent" />
                <circle
                  cx={p.x}
                  cy={p.y}
                  r={center ? 12 : 7}
                  fill={center ? '#7aa2f7' : '#9ece6a'}
                  stroke="rgba(200,207,220,0.4)"
                />
                <text x={p.x} y={p.y + (center ? 28 : 20)} textAnchor="middle" className="en-label">
                  {/* hop-2 ring is crowded: tooltip names it, a label would only collide and steal clicks */}
                  {n.hops > 1 ? '' : n.title.length > 22 ? `${n.title.slice(0, 21)}…` : n.title}
                </text>
                <title>{`click to re-center on ${n.title} (hop ${n.hops})`}</title>
              </g>
            );
          })}
        </svg>
      )}
      {hood && nodes.length < hood.nodes.length && (
        <p className="dim small">Showing the {nodes.length} nearest of {hood.nodes.length} notes — raise hops carefully.</p>
      )}
    </div>
  );
}
