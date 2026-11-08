import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import ForceGraph2D from 'react-force-graph-2d';
import { api, GraphData, Tag } from '../api';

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
interface GNode { id: string; title: string; tags: string[]; degree: number; level: 0 | 1; parent: string | null; x?: number; y?: number }
interface GLink { source: string | GNode; target: string | GNode; kind: string; weight: number }
// View-model handed to the force graph.
interface VNode { id: string; title: string; tags: string[]; degree: number; cr?: number; cluster?: string; members?: number; dim?: boolean; x?: number; y?: number }
interface VLink { source: string | VNode; target: string | VNode; kind: string; weight: number; n?: number; dim?: boolean }

// Callback param shapes: all-optional so they stay assignable whatever the lib's NodeObject is.
type GN = { id?: string | number; title?: string; tags?: string[]; degree?: number; cr?: number; cluster?: string; members?: number; dim?: boolean; x?: number; y?: number };
type GL = { kind?: string; weight?: number; n?: number; dim?: boolean };

const idStr = (v: unknown): string =>
  typeof v === 'string' ? v : String((v as { id?: string | number } | null)?.id ?? '');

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
    ctx.lineWidth = 1 / scale;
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

export default function Graph() {
  const nav = useNavigate();
  const [tags, setTags] = useState<Tag[]>([]);
  const [sel, setSel] = useState<string[]>([]); // highlighted tags
  const [detail, setDetail] = useState<0 | 1 | 2>(1);
  const [cluster, setCluster] = useState<string | null>(null);
  const [kinds, setKinds] = useState({ wikilink: true, semantic: true });
  const [data, setData] = useState<{ nodes: GNode[]; links: GLink[] }>({ nodes: [], links: [] });
  const [err, setErr] = useState('');
  const wrap = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });

  useEffect(() => { api.get<Tag[]>('/tags').then(setTags).catch(() => {}); }, []);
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
    const kindOk = (l: GLink) => kinds[l.kind as 'wikilink' | 'semantic'] ?? false;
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
        const k = a < b ? `${a}|${b}` : `${b}|${a}`;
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
        .map((n) => ({ id: n.id, title: n.title, tags: n.tags, degree: n.degree }));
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
      nodes = data.nodes.map((n) => ({ id: n.id, title: n.title, tags: n.tags, degree: n.degree }));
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

    // Tag highlighting: dim nodes not carrying any selected tag; links follow source.
    if (sel.length > 0) {
      const byId = new Map(nodes.map((n) => [n.id, n]));
      for (const n of nodes) n.dim = !n.tags.some((t) => sel.includes(t));
      for (const l of links) l.dim = byId.get(idStr(l.source))?.dim ?? false;
    }
    return { nodes, links };
  }, [data, detail, cluster, sel, kinds]);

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
        {(['wikilink', 'semantic'] as const).map((k) => (
          <label key={k} className="check">
            <input type="checkbox" checked={kinds[k]} onChange={(e) => setKinds({ ...kinds, [k]: e.target.checked })} />
            {k}
          </label>
        ))}
        {cluster && detail === 1 && (
          <button className="btn" onClick={() => setCluster(null)}>← all · {cluster} ({members.length})</button>
        )}
        {err && <span className="err">{err}</span>}
      </div>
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
          width={size.w}
          height={size.h}
          graphData={view}
          backgroundColor="#101014"
          nodeCanvasObject={paintNode}
          nodePointerAreaPaint={paintPointer}
          nodeLabel={(node: GN) =>
            node.cluster
              ? `${node.members} notes — click to zoom in`
              : `${node.title ?? ''} — ${(node.tags ?? []).join(', ') || 'untagged'}`}
          linkColor={(link: GL) =>
            link.dim
              ? 'rgba(120,130,150,0.05)'
              : link.kind === 'cluster'
                ? 'rgba(160,170,190,0.30)'
                : link.kind === 'parent'
                  ? 'rgba(140,150,165,0.5)'
                  : link.kind === 'wikilink'
                    ? 'rgba(122,162,247,0.5)'
                    : 'rgba(154,206,106,0.35)'}
          linkLineDash={(link: GL) => (link.kind === 'semantic' ? [4, 3] : link.kind === 'parent' ? [2, 3] : null)}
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
