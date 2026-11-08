import { FormEvent, useEffect, useState } from 'react';
import { api, Settings as S } from '../api';

export default function Settings() {
  const [s, setS] = useState<S | null>(null);
  const [msg, setMsg] = useState('');

  useEffect(() => {
    api.get<S>('/settings').then(setS).catch((e) => setMsg(String(e)));
  }, []);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!s) return;
    try {
      setS(await api.put<S>('/settings', s));
      setMsg('saved');
    } catch (er) {
      setMsg(String(er));
    }
    window.setTimeout(() => setMsg(''), 1500);
  };

  if (!s) return <div className="page"><p className="dim">{msg || 'Loading…'}</p></div>;

  const num = (v: string) => Number(v);
  return (
    <div className="page">
      <div className="bar-row"><h1>Settings</h1>{msg && <span className="dim">{msg}</span>}</div>
      <form onSubmit={save} className="form">
        <label>chat model
          <input value={s.models.chat} onChange={(e) => setS({ ...s, models: { ...s.models, chat: e.target.value } })} />
        </label>
        <label>embed model
          <input value={s.models.embed} onChange={(e) => setS({ ...s, models: { ...s.models, embed: e.target.value } })} />
        </label>
        <label>semantic edge threshold
          <input type="number" step="0.01" min="0" max="1" value={s.threshold_semantic_edge}
            onChange={(e) => setS({ ...s, threshold_semantic_edge: num(e.target.value) })} />
        </label>
        <label>retag shortlist size
          <input type="number" step="1" min="1" value={s.retag_shortlist}
            onChange={(e) => setS({ ...s, retag_shortlist: num(e.target.value) })} />
        </label>
        <label>scan interval (sec)
          <input type="number" step="1" min="0" value={s.scan_interval_sec}
            onChange={(e) => setS({ ...s, scan_interval_sec: num(e.target.value) })} />
        </label>
        <button className="btn primary" type="submit">save</button>
      </form>
    </div>
  );
}
