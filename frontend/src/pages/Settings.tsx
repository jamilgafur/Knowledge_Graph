import { FormEvent, useEffect, useState } from 'react';
import { api, Folder, getProject, Settings as S } from '../api';

export default function Settings() {
  const [s, setS] = useState<S | null>(null);
  const [msg, setMsg] = useState('');
  const [folders, setFolders] = useState<Folder[]>([]);
  const [newName, setNewName] = useState('');
  const [newPath, setNewPath] = useState('');

  const loadFolders = () => api.get<Folder[]>('/folders').then(setFolders).catch((e) => setMsg(String(e)));

  useEffect(() => {
    api.get<S>('/settings').then(setS).catch((e) => setMsg(String(e)));
    loadFolders();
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

  const addFolder = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await api.post('/folders', { name: newName, path: newPath || '.' });
      setNewName(''); setNewPath('');
      loadFolders();
      setMsg('folder added');
    } catch (er) {
      setMsg(String(er));
    }
  };

  const removeFolder = async (f: Folder) => {
    if (!window.confirm(`Remove folder "${f.name}"? Its files/notes are kept as stale history.`)) return;
    await api.del(`/folders/${f.id}`).catch((e) => setMsg(String(e)));
    loadFolders();
  };

  if (!s) return <div className="page"><p className="dim">{msg || 'Loading…'}</p></div>;

  const num = (v: string) => Number(v);
  return (
    <div className="page">
      <div className="bar-row">
        <h1>Settings</h1>{msg && <span className="dim">{msg}</span>}
        <a className="btn" href={`/api/backup?brain_project=${encodeURIComponent(getProject())}`} download>
          download backup
        </a>
      </div>

      <h2>Folders</h2>
      <table className="table">
        <tbody>
          {folders.map((f) => (
            <tr key={f.id}>
              <td>{f.name}</td>
              <td className="dim mono small">{f.root}</td>
              <td className="dim small">{f.last_scan_at ? `scanned ${f.last_scan_at}` : 'never scanned'}</td>
              <td><button className="btn danger" onClick={() => removeFolder(f)} disabled={folders.length <= 1}>×</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <form onSubmit={addFolder} className="form inline">
        <label>name <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="papers" /></label>
        <label>path (under sources root) <input value={newPath} onChange={(e) => setNewPath(e.target.value)} placeholder=". or sub/dir" /></label>
        <button className="btn primary" type="submit">add folder</button>
      </form>

      <h2>Brain settings</h2>
      <form onSubmit={save} className="form">
        <label>chat model
          <input value={s.models.chat} onChange={(e) => setS({ ...s, models: { ...s.models, chat: e.target.value } })} />
        </label>
        <label>embed model
          <input value={s.models.embed} onChange={(e) => setS({ ...s, models: { ...s.models, embed: e.target.value } })} />
        </label>
        <label>search relevance floor
          <input type="number" step="0.01" min="0" max="1" value={s.threshold_vector_hit}
            onChange={(e) => setS({ ...s, threshold_vector_hit: num(e.target.value) })} />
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
        <label className="check">
          <input type="checkbox" checked={s.refine_on_ingest}
            onChange={(e) => setS({ ...s, refine_on_ingest: e.target.checked })} />
          validate notes against their sources right after ingest (refinement phase)
        </label>
        <button className="btn primary" type="submit">save</button>
      </form>
    </div>
  );
}
