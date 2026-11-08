import { PointerEvent, useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { nextCard, reviewHistory, reviewSwipe, reviewUndo, ReviewCard, ReviewRow } from '../api';
import TagChip from '../components/TagChip';

const COMMIT_PX = 120;

export default function Review() {
  const [card, setCard] = useState<ReviewCard | null>(null);
  const [empty, setEmpty] = useState(false);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState('');
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [pos, setPos] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [fly, setFly] = useState<'left' | 'right' | null>(null);
  const seenRef = useRef<string[]>([]);
  const startRef = useRef<{ x: number; y: number } | null>(null);
  const toastTimer = useRef(0);

  const say = (msg: string) => {
    setToast(msg);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(''), 3000);
  };

  const loadHistory = useCallback(() => {
    reviewHistory(50, 0).then((r) => setRows(r.rows)).catch(() => {});
  }, []);

  // LLM-sourced cards can take seconds — keep the loading state visible.
  const fetchNext = useCallback(async (exclude: string[]) => {
    setLoading(true);
    try {
      const r = await nextCard(exclude);
      if ('empty' in r) { setCard(null); setEmpty(true); }
      else { setCard(r); setEmpty(false); }
    } catch {
      say('failed to fetch next card');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchNext(seenRef.current);
    loadHistory();
  }, [fetchNext, loadHistory]);

  const commit = useCallback((action: 'accept' | 'reject') => {
    if (!card || fly) return;
    setFly(action === 'accept' ? 'right' : 'left');
    reviewSwipe({
      note_slug: card.note.slug,
      suggestion: card.suggestion.name,
      reason: card.suggestion.reason,
      action,
    }).catch(() => say('swipe failed'));
    window.setTimeout(() => {
      seenRef.current = [...seenRef.current, card.note.slug];
      setPos({ x: 0, y: 0 });
      setFly(null);
      loadHistory();
      fetchNext(seenRef.current);
    }, 240);
  }, [card, fly, fetchNext, loadHistory]);

  const undo = useCallback(async () => {
    const r = await reviewUndo().catch(() => null);
    if (!r || !r.ok) { say(r?.message ?? 'nothing to undo'); return; }
    say(`undid ${r.action} of "${r.undone}" on ${r.note}`);
    if (r.note) seenRef.current = seenRef.current.filter((s) => s !== r.note);
    loadHistory();
    fetchNext(seenRef.current);
  }, [fetchNext, loadHistory]);

  // Keyboard: ←/→ swipe, u = undo.
  const keysRef = useRef({ commit, undo });
  keysRef.current = { commit, undo };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowRight') keysRef.current.commit('accept');
      else if (e.key === 'ArrowLeft') keysRef.current.commit('reject');
      else if (e.key === 'u') keysRef.current.undo();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const onDown = (e: PointerEvent<HTMLDivElement>) => {
    if (fly) return;
    startRef.current = { x: e.clientX - pos.x, y: e.clientY - pos.y };
    setDragging(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!startRef.current || fly) return;
    setPos({ x: e.clientX - startRef.current.x, y: e.clientY - startRef.current.y });
  };
  const onUp = () => {
    if (!startRef.current) return;
    startRef.current = null;
    setDragging(false);
    if (pos.x > COMMIT_PX) commit('accept');
    else if (pos.x < -COMMIT_PX) commit('reject');
    else setPos({ x: 0, y: 0 }); // springs back via CSS transition
  };

  const transform = fly
    ? `translate(${fly === 'right' ? 140 : -140}vw, ${pos.y}px) rotate(${fly === 'right' ? 24 : -24}deg)`
    : `translate(${pos.x}px, ${pos.y * 0.35}px) rotate(${pos.x / 18}deg)`;

  return (
    <div className="page">
      <div className="bar-row">
        <h1>Review</h1>
        <span className="dim">swipe tag suggestions → accept · ← reject</span>
        <button className="btn" onClick={undo}>undo (u)</button>
        {toast && <span className="toast">{toast}</span>}
      </div>
      <div className="review-layout">
        <div className="review-main">
          {loading && <p className="dim">finding next suggestion{card ? '' : ' (LLM cards take a few seconds)'}…</p>}
          {empty && !loading && (
            <div className="panel empty">
              <h3>Nothing left to review</h3>
              <p className="dim">Rescan or ingest more documents to get fresh suggestions.</p>
              <button className="btn primary" onClick={() => { seenRef.current = []; setEmpty(false); fetchNext([]); }}>
                Start fresh
              </button>
            </div>
          )}
          {!empty && card && !loading && (
            <>
              <div
                className={`swipe-card${dragging ? ' dragging' : ''}${fly ? ' flying' : ''}`}
                style={{ transform }}
                onPointerDown={onDown}
                onPointerMove={onMove}
                onPointerUp={onUp}
                onPointerCancel={onUp}
              >
                <div className="stamp stamp-no" style={{ opacity: Math.max(0, Math.min(1, -pos.x / COMMIT_PX)) }}>NO</div>
                <div className="stamp stamp-yes" style={{ opacity: Math.max(0, Math.min(1, pos.x / COMMIT_PX)) }}>YES</div>
                <div className="bar-row">
                  <Link to={`/notes/${card.note.slug}`} className="rev-title">{card.note.title}</Link>
                  {card.note.level === 1 && <span className="chip">idea</span>}
                </div>
                <p className="card-sum">{card.note.summary}</p>
                <div className="chips">
                  {card.note.tags.map((t) => <TagChip key={t} name={t} />)}
                  {card.note.pending_tags.map((t) => (
                    <span key={t} className="chip hollow" title="pending proposal">{t}</span>
                  ))}
                </div>
                <div className="suggest">
                  <span className={`badge ${card.suggestion.source}`}>{card.suggestion.source}</span>
                  <div className="suggest-tag">{card.suggestion.name}</div>
                  <div className="dim">{card.suggestion.reason}</div>
                </div>
              </div>
              <div className="swipe-btns">
                <button className="btn danger" onClick={() => commit('reject')}>← No</button>
                <button className="btn primary" onClick={() => commit('accept')}>Yes →</button>
              </div>
            </>
          )}
        </div>
        <aside className="panel review-side">
          <h3>History</h3>
          <div className="hist">
            {rows.map((r) => (
              <div key={r.id} className={`hrow${r.undone ? ' undone' : ''}`}>
                <span className={r.action === 'accept' ? 'hicon ok' : 'hicon bad'}>
                  {r.action === 'accept' ? '✓' : '✗'}
                </span>
                <span className="chip">{r.suggestion}</span>
                <Link className="hnote" to={`/notes/${r.note_slug}`} title={r.reason}>{r.note_slug}</Link>
                <span className="dim small right">{r.ts.slice(5, 16)}</span>
              </div>
            ))}
            {!rows.length && <p className="dim">No decisions yet.</p>}
          </div>
        </aside>
      </div>
    </div>
  );
}
