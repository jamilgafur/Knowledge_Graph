import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import ForceGraph2D from 'react-force-graph-2d';
import { api, GraphData, Settings, Tag } from '../api';

const PALETTE = ['#7aa2f7', '#9ece6a', '#e0af68', '#f7768e', '#bb9af7', '#2ac3de', '#ff9e64', '#73daca'];

// Deterministic color from first tag ('untagged' and empty get gray).
function colorFor(tags: string[]): string {
  const t = tags[0] === 'untagged' ? undefined : tags[0];
  if (!t) return '#565f89';
  let h = 0;
  for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

const UNTAGGED = 'untagged';
const clusterKey = (n: GNode) => n.tags[0] ?? UNTAGGED;

// Raw payload (lib mutates passed copies with x/y and object link endpoints).
interface GNode { id: string; title: string; tags: string[]; degree: number; level: 0 | 1; parent: string | null; date?: string; x?: number; y?: number }
interface GLink { source: string | GNode; target: string | GNode; kind: string; weight: number }
// View-model handed to the force graph.
interface VNode { id: string; title: string; tags: string[]; degree: number; date?: string; level?: 0 | 1; cr?: number; cluster?: string; members?: number; dim?: boolean; x?: number; y?: number; fx?: number; fy?: number }
interface VLink { source: string | VNode; target: string | VNode; kind: string; weight: number; n?: number; dim?: boolean }

// Callback param shapes: all-optional so they stay assignable whatever the lib's NodeObject is.
type GN = { id?: string | number; title?: string; tags?: string[]; degree?: number; date?: string; cr?: number; cluster?: string; members?: number; dim?: boolean; x?: number; y?: number };
type GL = { kind?: string; weight?: number; n?: number; dim?: boolean };

const idStr = (v: unknown): string =>
  typeof v === 'string' ? v : String((v as { id?: string | number } | null)?.id ?? '');

// radius grows with degree but saturates at 12 so a hub cannot take over the canvas
const radiusOf = (n: GN) => n.cr ?? 2.5 + Math.min(n.degree ?? 0, 12) * 0.7;

function paintNode(node: GN, ctx: CanvasRenderingContext2D, scale: number) {
  const x = node.x ?? 0;
  const y = node.y ?? 0;
  const r = radiusOf(node);
  if (node.dim) ctx.globalAlpha = 0.15;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, 2 * Math.PI);
  ctx.fillStyle = colorFor(node.tags ?? []);
  ctx.fill();
  if (node.cluster) {
    ctx.beginPath();
    ctx.arc(x, y, r + 2, 0, 2 * Math.PI);
    ctx.strokeStyle = 'rgba(200,207,220,0.35)';
    ctx.lineWidth = 1 / scale; // the canvas transform scales strokes: 1/scale keeps the ring 1px on screen through zoom
    ctx.stroke();
  }
  const fs = Math.max((node.cluster ? 11 : 9) / scale, 2.2);
  ctx.font = `${node.cluster ? '600 ' : ''}${fs}px system-ui, sans-serif`;
  ctx.textAlign = 'center';
  ctx.fillStyle = 'rgba(200, 207, 220, 0.85)';
  ctx.fillText(node.title ?? '', x, y + r + fs + 1);
  ctx.globalAlpha = 1;
}

function paintPointer(node: GN, color: string, ctx: CanvasRenderingContext2D) {
  ctx.beginPath();
  ctx.arc(node.x ?? 0, node.y ?? 0, radiusOf(node) + 2, 0, 2 * Math.PI);
  ctx.fillStyle = color;
  ctx.fill();
}

const STOPS = ['Overview', 'Notes', 'Detailed'] as const;

// Physics controls (persisted per browser). Slider semantics:
//   repulsion  -> many-body charge strength (d3 default 30)
//   attraction -> link strength multiplier (1 = d3's default 1/degree)
//   gravity    -> pull toward the origin (forceCenter has no strength setting, so it is emulated)
//   decay      -> velocity decay (d3 default 0.4)
const PHYS_DEFAULTS = { repulsion: 30, attraction: 1, linkDistance: 30, gravity: 0.3, decay: 0.4 };
type Physics = typeof PHYS_DEFAULTS;
const PHYS_KEY = 'brain.graphPhysics';

function gravityForce(strength: number) {
  let nodes: { x?: number; y?: number; vx: number; vy: number }[] = [];
  const f = (alpha: number) => {
    for (const n of nodes) {
      n.vx -= (n.x ?? 0) * strength * alpha;
      n.vy -= (n.y ?? 0) * strength * alpha;
    }
  };
  (f as unknown as { initialize: (ns: unknown) => void }).initialize = (ns) => {
    nodes = ns as typeof nodes;
  };
  return f;
}

// Timeline layout: x by date (left = older), level-0 band above its level-1 parts;
// nodes sharing a date stack vertically. fx/fy pin them against the force simulation.
function timelinePositions(nodes: VNode[]) {
  const day = (d?: string) => (d ? Date.parse(d) : NaN);
  const dated = nodes.filter((n) => !isNaN(day(n.date)));
  const ts = dated.map((n) => day(n.date));
  const t0 = ts.length ? Math.min(...ts) : 0;
  const t1 = ts.length ? Math.max(...ts) : 0;
  const span = Math.max(t1 - t0, 1); // floor: a one-date corpus would otherwise divide by zero
  const slots = new Map<number, number>();
  for (const n of dated) {
    const x = -350 + ((day(n.date) - t0) / span) * 700;
    const k = Math.round(x / 14); // quantize into 14px columns: near-equal dates share a stacking column
    const i = slots.get(k) ?? 0;
    slots.set(k, i + 1);
    // (i - 1.5) centers a typical 4-deep stack on its band instead of hanging below it
    const y = (n.level === 0 ? -60 : 60) + (i - 1.5) * 18;
    n.x = n.fx = x;
    n.y = n.fy = y;
  }
  let und = 0;
  for (const n of nodes) {
    if (!isNaN(day(n.date))) continue;
    n.x = n.fx = 430; // clears the ±350 date band: undated never collide with dated nodes
    n.y = n.fy = -70 + (und % 9) * 18; // y wraps every 9 rows: caps the stack height instead of running off canvas
    und++;
  }
}

export default function Graph() {
  const nav = useNavigate();
  const [tags, setTags] = useState<Tag[]>([]);
  const [sel, setSel] = useState<string[]>([]); // highlighted tags
  const [detail, setDetail] = useState<0 | 1 | 2>(2); // default shows each doc broken into its parts
  const [cluster, setCluster] = useState<string | null>(null);
  const [kinds, setKinds] = useState({ wikilink: true, semantic: true, xdoc: true, usage: true });
  const [layout, setLayout] = useState<'force' | 'timeline'>('force');
  const [phys, setPhys] = useState<Physics>(() => {
    try {
      return { ...PHYS_DEFAULTS, ...JSON.parse(localStorage.getItem(PHYS_KEY) || '{}') };
    } catch {
      return PHYS_DEFAULTS;
    }
  });
  const [physOpen, setPhysOpen] = useState(false);
  const fg = useRef<any>(null); // force-graph instance (d3Force / d3VelocityDecay / reheat API)
  const [data, setData] = useState<{ nodes: GNode[]; links: GLink[] }>({ nodes: [], links: [] });
  const [err, setErr] = useState('');
  const wrap = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });

  useEffect(() => { api.get<Tag[]>('/tags').then(setTags).catch(() => {}); }, []);
  useEffect(() => { api.get<Settings>('/settings').then((s) => setLayout(s.graph_layout)).catch(() => {}); }, []);

  useEffect(() => {
    api.get<GraphData>('/graph')
      .then((g) => setData({ nodes: g.nodes.map((n) => ({ ...n })), links: g.links.map((l) => ({ ...l })) }))
      .catch((e) => setErr(String(e)));
  }, []);

  useEffect(() => {
    const el = wrap.current!;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const view = useMemo<{ nodes: VNode[]; links: VLink[] }>(() => {
    const kindOk = (l: GLink) =>
      kinds[l.kind as 'wikilink' | 'semantic' | 'xdoc' | 'usage'] ?? false;
    // Group level-0 nodes by first tag (used by Overview and by cluster filter).
    const groups = new Map<string, GNode[]>();
    for (const n of data.nodes) {
      if (n.level !== 0) continue;
      const key = clusterKey(n);
      const g = groups.get(key);
      if (g) g.push(n); else groups.set(key, [n]);
    }
    let nodes: VNode[] = [];
    let links: VLink[] = [];

    if (detail === 0) {
      // Overview: big cluster nodes (>=2 members) or plain nodes; aggregated links.
      const viewId = new Map<string, string>();
      for (const [key, ms] of groups) {
        if (ms.length === 1) {
          nodes.push({ id: ms[0].id, title: ms[0].title, tags: ms[0].tags, degree: ms[0].degree });
          viewId.set(ms[0].id, ms[0].id);
        } else {
          const id = `cluster:${key}`;
          nodes.push({ id, title: `${key} (${ms.length})`, tags: [key], degree: 0, cluster: key, members: ms.length, cr: 6 + Math.min(ms.length, 24) * 0.9 });
          for (const m of ms) viewId.set(m.id, id);
        }
      }
      const agg = new Map<string, VLink>();
      for (const l of data.links) {
        if (!kindOk(l)) continue;
        const a = viewId.get(idStr(l.source));
        const b = viewId.get(idStr(l.target));
        if (!a || !b || a === b) continue;
        const k = a < b ? `${a}|${b}` : `${b}|${a}`; // sorted pair key: A→B and B→A land on one cluster edge
        const cur = agg.get(k);
        if (cur) { cur.weight += l.weight; cur.n = (cur.n ?? 1) + 1; }
        else agg.set(k, { source: a, target: b, kind: 'cluster', weight: l.weight, n: 1 });
      }
      links = [...agg.values()];
    } else if (detail === 1) {
      // Notes: level-0 only (optionally one cluster's members), normal links.
      const allow: Set<string> | null = cluster
        ? new Set((groups.get(cluster) ?? []).map((n) => n.id))
        : null;
      nodes = data.nodes
        .filter((n) => n.level === 0 && (!allow || allow.has(n.id)))
        .map((n) => ({ id: n.id, title: n.title, tags: n.tags, degree: n.degree, date: n.date, level: n.level }));
      const seen = new Set(nodes.map((n) => n.id));
      for (const l of data.links) {
        if (!kindOk(l)) continue;
        const a = idStr(l.source);
        const b = idStr(l.target);
        if (seen.has(a) && seen.has(b)) links.push({ source: a, target: b, kind: l.kind, weight: l.weight });
      }
    } else {
      // Detailed: all nodes + structural parent→child links.
      const seen = new Set(data.nodes.map((n) => n.id));
      nodes = data.nodes.map((n) => ({ id: n.id, title: n.title, tags: n.tags, degree: n.degree, date: n.date, level: n.level }));
      for (const l of data.links) {
        if (!kindOk(l)) continue;
        const a = idStr(l.source);
        const b = idStr(l.target);
        if (seen.has(a) && seen.has(b)) links.push({ source: a, target: b, kind: l.kind, weight: l.weight });
      }
      for (const n of data.nodes) {
        if (n.level === 1 && n.parent && seen.has(n.parent)) {
          links.push({ source: n.parent, target: n.id, kind: 'parent', weight: 0.3 });
        }
      }
    }

    // Timeline layout pins nodes to their dates (Overview keeps physics: clusters have no date)
    if (layout === 'timeline' && detail !== 0) timelinePositions(nodes);

    // Tag highlighting: dim nodes not carrying any selected tag; links follow source.
    if (sel.length > 0) {
      const byId = new Map(nodes.map((n) => [n.id, n]));
      for (const n of nodes) n.dim = !n.tags.some((t) => sel.includes(t));
      for (const l of links) l.dim = byId.get(idStr(l.source))?.dim ?? false;
    }
    return { nodes, links };
  }, [data, detail, cluster, sel, kinds, layout]);

  // Physics controls -> live d3 forces, persisted and re-applied whenever data or sliders change.
  // (Below the view useMemo: the deps array must not touch `view` before it exists.)
  useEffect(() => {
    localStorage.setItem(PHYS_KEY, JSON.stringify(phys));
    const g = fg.current;
    if (!g) return;
    // degrees from the RENDERED links: cluster aggregation changes the counts d3 would see
    const deg = new Map<string, number>();
    for (const l of view.links) {
      const a = idStr(l.source);
      const b = idStr(l.target);
      deg.set(a, (deg.get(a) ?? 0) + 1);
      deg.set(b, (deg.get(b) ?? 0) + 1);
    }
    g.d3Force('charge')?.strength(-phys.repulsion);
    g.d3Force('link')
      ?.distance(phys.linkDistance)
      // attraction/min(degree) is d3's default link strength (1/degree), scaled by the slider
      .strength((l: { source: unknown; target: unknown }) =>
        phys.attraction / Math.min(deg.get(idStr(l.source)) ?? 1, deg.get(idStr(l.target)) ?? 1));
    g.d3Force('center', gravityForce(phys.gravity));
    g.d3VelocityDecay(phys.decay);
    g.d3ReheatSimulation(); // slider changes are felt now, not at the next data change
  }, [view, phys]);

  const members = useMemo(
    () => (cluster ? data.nodes.filter((n) => n.level === 0 && clusterKey(n) === cluster) : []),
    [data, cluster],
  );

  return (
    <div className="page-fill">
      <div className="bar-row">
        <h1>Graph</h1>
        <div className="slider">
          <input type="range" min={0} max={2} step={1} value={detail}
            onChange={(e) => setDetail(Number(e.target.value) as 0 | 1 | 2)} />
          <div className="slider-labels">
            {STOPS.map((s, i) => (
              <span key={s} className={detail === i ? 'on' : ''} onClick={() => setDetail(i as 0 | 1 | 2)}>{s}</span>
            ))}
          </div>
        </div>
        {layout === 'timeline' && (
          <span style={{ opacity: 0.65, fontSize: '0.8em' }}>
            timeline: older ← → newer · undated at right{detail === 0 ? ' (overview keeps physics)' : ''}
          </span>
        )}
        {(['wikilink', 'semantic', 'usage'] as const).map((k) => (
          <label key={k} className="check">
            <input type="checkbox" checked={kinds[k]} onChange={(e) => setKinds({ ...kinds, [k]: e.target.checked })} />
            {k}
          </label>
        ))}
        <button className="btn" onClick={() => setPhysOpen((o) => !o)} title="graph physics">
          {physOpen ? '× physics' : '⚙ physics'}
        </button>
        {cluster && detail === 1 && (
          <button className="btn" onClick={() => setCluster(null)}>← all · {cluster} ({members.length})</button>
        )}
        {err && <span className="err">{err}</span>}
      </div>
      {physOpen && (
        <div className="panel">
          <h3>physics</h3>
          {([
            ['repulsion', 'repulsion (charge)', 0, 200, 5],
            ['attraction', 'attraction (link strength)', 0, 2, 0.05],
            ['linkDistance', 'link distance', 5, 200, 5],
            ['gravity', 'gravity (centering)', 0, 1, 0.05],
            ['decay', 'motion decay', 0.05, 0.9, 0.05],
          ] as const).map(([key, label, min, max, step]) => (
            <label key={key}>
              {label} <b>{phys[key]}</b>
              <input type="range" min={min} max={max} step={step} value={phys[key]}
                onChange={(e) => setPhys((p) => ({ ...p, [key]: Number(e.target.value) }) as Physics)} />
            </label>
          ))}
          {layout === 'timeline' && (
            <p style={{ opacity: 0.65 }}>timeline pins nodes — switch the layout to force to feel these</p>
          )}
          <button className="btn link" onClick={() => setPhys(PHYS_DEFAULTS)}>reset</button>
        </div>
      )}
      <div className="chips">
        {tags.map((t) => {
          const on = sel.includes(t.name);
          return (
            <span key={t.name} className="chip chip-link" title={`${t.note_count} notes`}
              style={on ? { background: colorFor([t.name]), color: '#101014', borderColor: 'transparent' } : undefined}
              onClick={() => setSel((s) => (on ? s.filter((x) => x !== t.name) : [...s, t.name]))}>
              {t.name}
            </span>
          );
        })}
        {sel.length > 0 && <button className="btn link" onClick={() => setSel([])}>clear</button>}
      </div>
      {detail === 1 && cluster && members.length > 0 && (
        <div className="panel">
          <h3>{cluster} · {members.length} notes</h3>
          <div className="members">{members.map((m) => <Link key={m.id} to={`/notes/${m.id}`}>{m.title}</Link>)}</div>
        </div>
      )}
      <div className="graph-wrap" ref={wrap}>
        <ForceGraph2D
          ref={fg}
          width={size.w}
          height={size.h}
          graphData={view}
          backgroundColor="#101014"
          nodeCanvasObject={paintNode}
          nodePointerAreaPaint={paintPointer}
          nodeLabel={(node: GN) =>
            node.cluster
              ? `${node.members} notes — click to zoom in`
              : `${node.title ?? ''}${node.date ? ` · ${node.date}` : ''} — ${(node.tags ?? []).join(', ') || 'untagged'}`}
          linkColor={(link: GL) =>
            link.dim
              ? 'rgba(120,130,150,0.05)'
              : link.kind === 'cluster'
                ? 'rgba(160,170,190,0.30)'
                : link.kind === 'parent'
                  ? 'rgba(140,150,165,0.5)'
                  : link.kind === 'wikilink'
                    ? 'rgba(122,162,247,0.5)'
                    : link.kind === 'xdoc'
                      ? 'rgba(230,170,90,0.45)'
                      : 'rgba(154,206,106,0.35)'}
          linkLineDash={(link: GL) => (link.kind === 'xdoc' ? [1, 3] : link.kind === 'semantic' ? [4, 3] : link.kind === 'parent' ? [2, 3] : null)}
          linkWidth={(link: GL) =>
            link.kind === 'cluster' ? 1 + Math.min(link.weight ?? 0, 8) : link.kind === 'parent' ? 0.6 : 0.5 + (link.weight ?? 0)}
          linkLabel={(link: GL) => (link.kind === 'cluster' ? `${link.n ?? 1} links · Σ ${(link.weight ?? 0).toFixed(2)}` : '')}
          onNodeClick={(node: GN) => {
            if (node.cluster) { setCluster(node.cluster); setDetail(1); return; }
            if (node.id != null) nav(`/notes/${node.id}`);
          }}
          cooldownTicks={120}
        />
      </div>
    </div>
  );
}
