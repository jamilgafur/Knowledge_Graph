import { FormEvent, ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, chatSession, chatSessions, ChatResponse, ChatSession, Citation } from '../api';

interface Msg { role: 'user' | 'assistant'; content: string; citations?: Citation[] }

// Render answer text with [n] markers as clickable superscripts.
function Answer({ text, cites, open, onToggle }: { text: string; cites: Citation[]; open: number | null; onToggle: (n: number) => void }) {
  const byN = new Map(cites.map((c) => [c.n, c]));
  const parts: ReactNode[] = [];
  const re = /\[(\d+)\]/g;
  let last = 0, k = 0, m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    const n = Number(m[1]);
    parts.push(
      byN.has(n)
        ? <sup key={k++}><button className={`cite${open === n ? ' on' : ''}`} onClick={() => onToggle(n)} title="show source">[{n}]</button></sup>
        : m[0],
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  const sel = open !== null ? byN.get(open) : undefined;
  return (
    <div className="answer">
      {parts}
      {/* citations not referenced inline still get a chip */}
      <div className="chips">
        {cites.filter((c) => !(open === c.n) && !new RegExp(`\\[${c.n}\\]`).test(text)).map((c) => (
          <button key={c.n} className="cite" onClick={() => onToggle(c.n)}>[{c.n}]</button>
        ))}
      </div>
      {sel && (
        <div className="cite-card">
          <div><Link to={`/notes/${sel.note_slug}`}>{sel.note_slug}</Link> <span className="dim mono small">{sel.path} · page {sel.page}</span></div>
          <div className="card-sum">{sel.snippet}</div>
        </div>
      )}
    </div>
  );
}

export default function Chat() {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [session, setSession] = useState<string | undefined>();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<{ i: number; n: number } | null>(null);
  const logRef = useRef<HTMLDivElement>(null);

  const loadSessions = useCallback(() => {
    chatSessions().then(setSessions).catch(() => {});
  }, []);
  useEffect(() => { loadSessions(); }, [loadSessions]);

  const openSession = async (sid: string) => {
    if (!sid) return;
    try {
      const r = await chatSession(sid);
      setSession(r.id);
      setMsgs(r.messages.map((m) => ({ role: m.role, content: m.content, citations: m.citations })));
      setOpen(null);
    } catch { /* keep the current chat on a failed load */ }
  };

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [msgs, busy]);

  const send = async (e: FormEvent) => {
    e.preventDefault();
    const text = input.trim();
    if (!text || busy) return;
    setInput('');
    setMsgs((ms) => [...ms, { role: 'user', content: text }]);
    setBusy(true);
    try {
      const r = await api.post<ChatResponse>('/chat', { ...(session ? { session_id: session } : {}), message: text });
      setSession(r.session_id);
      setMsgs((ms) => [...ms, { role: 'assistant', content: r.answer, citations: r.citations }]);
      loadSessions();
    } catch (er) {
      setMsgs((ms) => [...ms, { role: 'assistant', content: `⚠ ${String(er)}` }]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page-fill chat">
      <div className="bar-row">
        <h1>Chat</h1>
        {session && <span className="dim mono small">session {session.slice(0, 8)}</span>}
        <select value="" onChange={(e) => openSession(e.target.value)} title="reopen a past chat">
          <option value="">past chats…</option>
          {sessions.map((s) => (
            <option key={s.id} value={s.id}>
              {s.last_at.slice(5, 16)} · {s.messages} message{s.messages === 1 ? '' : 's'}
            </option>
          ))}
        </select>
        {session && <button className="btn" onClick={() => { setSession(undefined); setMsgs([]); setOpen(null); }}>new chat</button>}
      </div>
      <div className="chat-log" ref={logRef}>
        {msgs.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            <div className="msg-role">{m.role}</div>
            {m.role === 'assistant' ? (
              <Answer text={m.content} cites={m.citations ?? []} open={open?.i === i ? open.n : null}
                onToggle={(n) => setOpen((o) => (o && o.i === i && o.n === n ? null : { i, n }))} />
            ) : (
              <div className="answer">{m.content}</div>
            )}
          </div>
        ))}
        {!msgs.length && <p className="dim">Ask about your notes. Answers cite sources like [1].</p>}
        {busy && <p className="dim">thinking…</p>}
      </div>
      <form onSubmit={send} className="bar-row chat-input">
        <input className="grow" value={input} onChange={(e) => setInput(e.target.value)} placeholder="message…" autoFocus />
        <button className="btn primary" type="submit" disabled={busy}>send</button>
      </form>
    </div>
  );
}
