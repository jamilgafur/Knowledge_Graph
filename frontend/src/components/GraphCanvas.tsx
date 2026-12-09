import { useEffect, useMemo, useRef, useState } from 'react';
import { Community, GraphData } from '../api';

// Interactive whole-graph view. The earlier force view was dropped as a hairball — what makes
// this one readable is the interactivity around the layout: pan/zoom, drag nodes, hover to
// spotlight one neighborhood, and filters (edge kinds, degree floor, search) to thin the mesh.
// Hand-rolled spring-charge simulation on canvas: no viz dependency, deterministic init.
// shortcut: O(n²) repulsion is comfortable to ~1000 drawn nodes; add a quadtree (or the
// planned server-side LOD) if a corpus outgrows the filters.

const BASE_KINDS = new Set(['link', 'similar', 'related', 'used-together', 'guessed']);
const REPULSE = 2400; // pair push (scaled by 1/d², only within REPEL_R)
const REPEL_R = 280; // beyond this pairs don't repel — keeps the tick cost near-linear
const SPRING = 95; // preferred link length
const DAMP = 0.85;
const COOL = 0.985; // alpha decay per tick

interface SimNode {
  id: string; title: string; degree: number; level: number; validation: string;
  x: number; y: number; vx: number; vy: number;
}
interface SimLink { source: string; target: string; kind: string; weight: number }

interface Sim {
  nodes: SimNode[]; links: SimLink[]; alpha: number; dirty: boolean;
  transform: { k: number; x: number; y: number };
  hover: string; drag: string; panFrom: { x: number; y: number; tx: number; ty: number } | null;
  moved: number; lastSeed: number;
}

// deterministic pseudo-random from a string (stable layout across renders)
const hash = (s: string) => {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return (h >>> 0) / 4294967295;
};

const communityHue = new Map<string, number>();
const hueOf = (label: string) => {
  if (!communityHue.has(label)) communityHue.set(label, Math.floor(hash(label) * 360));
  return communityHue.get(label)!;
};

export default function GraphCanvas({
  graph,
  communities,
  selected,
  onSelect,
}: {
  graph: GraphData | null;
  communities: Community[];
  selected: string;
  onSelect: (slug: string) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const [kindsOff, setKindsOff] = useState<Set<string>>(new Set());
  const [minDegree, setMinDegree] = useState(0);
  const [query, setQuery] = useState('');
  const [labels, setLabels] = useState(true);
  const [hover, setHover] = useState('');
  const [seed, setSeed] = useState(0); // bump to re-run the layout

  const sim = useRef<Sim>({
    nodes: [], links: [], alpha: 1, dirty: true,
    transform: { k: 1, x: 0, y: 0 }, hover: '', drag: '', panFrom: null, moved: 0, lastSeed: 0,
  });
  // the canvas event handlers read these; refs keep them out of the effect re-creation
  const props = useRef({ selected, onSelect, labels, query });
  props.current = { selected, onSelect, labels, query };

  const communityOf = useMemo(() => {
    const m = new Map<string, string>();
    communities.forEach((c) => c.members.forEach((s) => m.set(s, c.label)));
    return m;
  }, [communities]);

  const kinds = useMemo(
    () => [...new Set((graph?.links ?? []).map((l) => l.kind))].sort(),
    [graph],
  );

  // (re)build the simulation world when data or filters change; positions survive re-filters
  useEffect(() => {
    const st = sim.current;
    // a re-layout (seed bump) throws the old positions away; a filter change keeps them
    const keep = st.lastSeed === seed ? new Map(st.nodes.map((n) => [n.id, n])) : new Map<string, SimNode>();
    st.lastSeed = seed;
    const nodes: SimNode[] = (graph?.nodes ?? [])
      .filter((n) => n.degree >= minDegree)
      .map((n) => {
        const prev = keep.get(n.id);
        const angle = hash(n.id) * 2 * Math.PI;
        const radius = 120 + hash(n.id + 'r') * 380;
        return {
          id: n.id, title: n.title, degree: n.degree, level: n.level, validation: n.validation ?? '',
          x: prev ? prev.x : Math.cos(angle) * radius,
          y: prev ? prev.y : Math.sin(angle) * radius,
          vx: prev ? prev.vx : 0, vy: prev ? prev.vy : 0,
        };
      });
    const ids = new Set(nodes.map((n) => n.id));
    const links: SimLink[] = (graph?.links ?? []).filter(
      (l) => !kindsOff.has(l.kind) && ids.has(l.source) && ids.has(l.target),
    );
    st.nodes = nodes;
    st.links = links;
    st.alpha = 1;
    st.dirty = true;
  }, [graph, kindsOff, minDegree, seed]);

  useEffect(() => {
    sim.current.hover = hover;
    sim.current.dirty = true;
  }, [hover]);

  // one rAF loop for the canvas lifetime: ticks while hot, draws while dirty
  useEffect(() => {
    const st = sim.current;
    let raf = 0;
    const byId = () => new Map(st.nodes.map((n) => [n.id, n]));

    const tick = () => {
      const idx = byId();
      for (let i = 0; i < st.nodes.length; i++) {
        const a = st.nodes[i];
        for (let j = i + 1; j < st.nodes.length; j++) {
          const b = st.nodes[j];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const d2 = dx * dx + dy * dy;
          if (d2 > REPEL_R * REPEL_R || d2 === 0) continue;
          const d = Math.sqrt(d2);
          const f = (REPULSE / d2) * st.alpha;
          a.vx -= (dx / d) * f; a.vy -= (dy / d) * f;
          b.vx += (dx / d) * f; b.vy += (dy / d) * f;
        }
      }
      for (const l of st.links) {
        const a = idx.get(l.source);
        const b = idx.get(l.target);
        if (!a || !b) continue;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = (d - SPRING) * 0.02 * (0.5 + l.weight) * st.alpha;
        a.vx += (dx / d) * f; a.vy += (dy / d) * f;
        b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
      }
      for (const n of st.nodes) {
        n.vx -= n.x * 0.008 * st.alpha; // center gravity keeps the component together
        n.vy -= n.y * 0.008 * st.alpha;
        if (st.drag === n.id) { n.vx = 0; n.vy = 0; continue; }
        n.x += n.vx * DAMP; n.y += n.vy * DAMP;
        n.vx *= DAMP; n.vy *= DAMP;
      }
      st.alpha *= COOL;
    };

    const draw = () => {
      const cv = canvasRef.current;
      if (!cv) return;
      const ctx = cv.getContext('2d');
      if (!ctx) return;
      const { k, x: tx, y: ty } = st.transform;
      const dpr = window.devicePixelRatio || 1;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cv.width / dpr, cv.height / dpr);
      const idx = byId();
      const hoverId = st.hover;
      const neighbors = new Set<string>();
      if (hoverId) {
        for (const l of st.links) {
          if (l.source === hoverId) neighbors.add(l.target);
          if (l.target === hoverId) neighbors.add(l.source);
        }
      }
      for (const l of st.links) {
        const a = idx.get(l.source);
        const b = idx.get(l.target);
        if (!a || !b) continue;
        const typed = !BASE_KINDS.has(l.kind);
        const on = !hoverId || l.source === hoverId || l.target === hoverId;
        ctx.globalAlpha = hoverId ? (on ? 0.85 : 0.06) : typed ? 0.5 : 0.28;
        ctx.strokeStyle = typed ? '#e0af68' : '#7aa2f7';
        ctx.lineWidth = (typed ? 1.5 : 0.9) * Math.min(k, 2.2);
        ctx.beginPath();
        ctx.moveTo(a.x * k + tx, a.y * k + ty);
        ctx.lineTo(b.x * k + tx, b.y * k + ty);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      for (const n of st.nodes) {
        const x = n.x * k + tx;
        const y = n.y * k + ty;
        const on = !hoverId || n.id === hoverId || neighbors.has(n.id);
        const r = (3 + Math.sqrt(Math.max(n.degree, 0)) * 1.9) * Math.min(Math.max(k, 0.6), 1.8);
        const comm = communityOf.get(n.id);
        ctx.globalAlpha = on ? 1 : 0.15;
        ctx.beginPath();
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fillStyle = comm ? `hsl(${hueOf(comm)}, 55%, 62%)` : '#7aa2f7';
        ctx.fill();
        if (n.validation === 'questionable' || n.validation === 'refuted') {
          ctx.lineWidth = 2;
          ctx.strokeStyle = n.validation === 'refuted' ? '#f7768e' : '#e0af68';
          ctx.stroke();
        }
        if (n.id === props.current.selected) {
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = '#c0caf5';
          ctx.stroke();
        }
        const wantsLabel =
          props.current.labels &&
          k >= 0.5 &&
          (n.degree >= 3 || n.id === hoverId || n.id === props.current.selected ||
            (!!props.current.query && n.title.toLowerCase().includes(props.current.query)));
        if (wantsLabel) {
          ctx.font = `${Math.max(10, 11 * Math.min(k, 1.4))}px system-ui, sans-serif`;
          ctx.textAlign = 'center';
          ctx.fillStyle = 'rgba(200,207,220,0.92)';
          ctx.fillText(n.title.length > 26 ? `${n.title.slice(0, 25)}…` : n.title, x, y + r + 12);
        }
      }
      ctx.globalAlpha = 1;
    };

    const frame = () => {
      if (st.alpha > 0.004) {
        tick();
        st.dirty = true;
      }
      if (st.dirty) {
        draw();
        st.dirty = false;
      }
      raf = requestAnimationFrame(frame);
    };

    const resize = () => {
      const cv = canvasRef.current;
      const wrap = wrapRef.current;
      if (!cv || !wrap) return;
      const dpr = window.devicePixelRatio || 1;
      cv.width = wrap.clientWidth * dpr;
      cv.height = wrap.clientHeight * dpr;
      cv.style.width = `${wrap.clientWidth}px`;
      cv.style.height = `${wrap.clientHeight}px`;
      if (!st.transform.x && !st.transform.y) {
        st.transform.x = wrap.clientWidth / 2;
        st.transform.y = wrap.clientHeight / 2;
      }
      st.dirty = true;
    };
    resize();
    window.addEventListener('resize', resize);
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', resize);
    };
    // communityOf feeds draw() through a ref-free closure; keyed on purpose
  }, [communityOf]);

  // pointer interaction: wheel zoom, background pan, node drag + click select
  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv) return;
    const st = sim.current;
    const pos = (e: PointerEvent | WheelEvent) => {
      const r = cv.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const hit = (p: { x: number; y: number }) => {
      const { k, x: tx, y: ty } = st.transform;
      let best = '';
      let bestD = 16;
      for (const n of st.nodes) {
        const d = Math.hypot(n.x * k + tx - p.x, n.y * k + ty - p.y);
        if (d < bestD) { best = n.id; bestD = d; }
      }
      return best;
    };

    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const p = pos(e);
      const t = st.transform;
      const k = Math.min(8, Math.max(0.1, t.k * Math.exp(-e.deltaY * 0.0012)));
      t.x = p.x - ((p.x - t.x) * k) / t.k;
      t.y = p.y - ((p.y - t.y) * k) / t.k;
      t.k = k;
      st.dirty = true;
    };
    const onDown = (e: PointerEvent) => {
      const p = pos(e);
      const id = hit(p);
      st.moved = 0;
      if (id) st.drag = id;
      else st.panFrom = { x: p.x, y: p.y, tx: st.transform.x, ty: st.transform.y };
      cv.setPointerCapture(e.pointerId);
    };
    const onMove = (e: PointerEvent) => {
      const p = pos(e);
      if (st.drag) {
        const n = st.nodes.find((x) => x.id === st.drag);
        if (n) {
          const { k, x: tx, y: ty } = st.transform;
          n.x = (p.x - tx) / k;
          n.y = (p.y - ty) / k;
          st.alpha = Math.max(st.alpha, 0.12); // dragging locally re-heats the layout
          st.moved += 1;
          st.dirty = true;
        }
      } else if (st.panFrom) {
        st.transform.x = st.panFrom.tx + (p.x - st.panFrom.x);
        st.transform.y = st.panFrom.ty + (p.y - st.panFrom.y);
        st.moved += 1;
        st.dirty = true;
      } else {
        const id = hit(p);
        if (id !== st.hover) {
          st.hover = id;
          st.dirty = true;
          setHover(id); // tooltip/label state for React-side hints
        }
      }
    };
    const onUp = () => {
      if (st.drag && st.moved < 4) props.current.onSelect(st.drag); // click, not drag
      st.drag = '';
      st.panFrom = null;
      st.dirty = true;
    };
    const onLeave = () => {
      if (sim.current.hover) {
        sim.current.hover = '';
        sim.current.dirty = true;
        setHover('');
      }
    };
    cv.addEventListener('wheel', onWheel, { passive: false });
    cv.addEventListener('pointerdown', onDown);
    cv.addEventListener('pointermove', onMove);
    cv.addEventListener('pointerup', onUp);
    cv.addEventListener('pointerleave', onLeave);
    return () => {
      cv.removeEventListener('wheel', onWheel);
      cv.removeEventListener('pointerdown', onDown);
      cv.removeEventListener('pointermove', onMove);
      cv.removeEventListener('pointerup', onUp);
      cv.removeEventListener('pointerleave', onLeave);
    };
  }, []);

  const toggleKind = (kind: string) => {
    setKindsOff((prev) => {
      const next = new Set(prev);
      if (next.has(kind)) next.delete(kind);
      else next.add(kind);
      return next;
    });
  };

  const drawn = useMemo(() => (graph?.nodes ?? []).filter((n) => n.degree >= minDegree).length, [graph, minDegree]);

  return (
    <div>
      <div className="bar-row wrap graph-controls">
        <label className="check">
          min links
          <input
            type="range" min={0} max={10} value={minDegree}
            onChange={(e) => setMinDegree(Number(e.target.value))}
            title="hide notes with fewer relations than this"
          />
          <span className="dim small">{minDegree}</span>
        </label>
        <input
          className="grow"
          placeholder="highlight title…"
          value={query}
          onChange={(e) => setQuery(e.target.value.toLowerCase())}
          title="highlight matching notes"
        />
        <label className="check">
          <input type="checkbox" checked={labels} onChange={(e) => setLabels(e.target.checked)} /> labels
        </label>
        <button className="btn" onClick={() => setSeed((s) => s + 1)} title="re-run the force layout">
          re-layout
        </button>
      </div>
      <div className="bar-row wrap graph-controls">
        {kinds.map((kind) => (
          <label className="check" key={kind}>
            <input type="checkbox" checked={!kindsOff.has(kind)} onChange={() => toggleKind(kind)} />
            <span className={BASE_KINDS.has(kind) ? 'gdot gdot-base' : 'gdot gdot-typed'} />
            {kind}
          </label>
        ))}
      </div>
      <div className="graph-wrap" ref={wrapRef}>
        <canvas
          ref={canvasRef}
          role="img"
          aria-label={`Knowledge graph, ${drawn} notes. Interactive: drag to pan, scroll to zoom, drag nodes, click to select.`}
          title="drag background to pan · scroll to zoom · drag nodes · click to select"
        />
        {hover && (
          <div className="graph-tip">
            {graph?.nodes.find((n) => n.id === hover)?.title ?? hover}
            <span className="dim small"> — click to select</span>
          </div>
        )}
        {!graph && <p className="dim graph-empty">loading graph…</p>}
        {graph && !drawn && <p className="dim graph-empty">every note is filtered out — lower “min links”.</p>}
      </div>
    </div>
  );
}
