import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, FileEntry, fmtSize } from '../api';
import JobProgress from '../components/JobProgress';

interface TNode { name: string; kids: Map<string, TNode>; file?: FileEntry }

function buildTree(files: FileEntry[]): TNode {
  const root: TNode = { name: '', kids: new Map() };
  for (const f of files) {
    const parts = f.path.split('/').filter(Boolean);
    let cur = root;
    parts.forEach((p, i) => {
      if (!cur.kids.has(p)) cur.kids.set(p, { name: p, kids: new Map() });
      cur = cur.kids.get(p)!;
      if (i === parts.length - 1) cur.file = f;
    });
  }
  return root;
}

function Node({ node, path, depth, collapsed, toggle, onReindex, jobs }: {
  node: TNode; path: string; depth: number; collapsed: Set<string>;
  toggle: (p: string) => void; onReindex: (f: FileEntry) => void; jobs: Record<string, string>;
}) {
  const kids = [...node.kids.values()].sort((a, b) =>
    Number(!a.file) === Number(!b.file) ? a.name.localeCompare(b.name) : a.file ? 1 : -1);
  return (
    <>
      {kids.map((k) => {
        const p = path ? `${path}/${k.name}` : k.name;
        const isCollapsed = collapsed.has(p);
        return (
          <div key={p}>
            <div className="frow" style={{ paddingLeft: depth * 16 }}>
              {k.file ? (
                <>
                  <span className="fname">
                    {k.file.note_slug ? <Link to={`/notes/${k.file.note_slug}`}>{k.name}</Link> : k.name}
                  </span>
                  <span className="dim small">{k.file.type}</span>
                  <span className="dim small num">{fmtSize(k.file.size)}</span>
                  <span className={`badge st-${k.file.status}`}>{k.file.status}</span>
                  <span className="dim small mono" title={k.file.sha256}>{k.file.sha256.slice(0, 8)}</span>
                  <button className="btn" onClick={() => onReindex(k.file!)} disabled={!!jobs[k.file!.path]}>reindex</button>
                </>
              ) : (
                <span className="fname dir" onClick={() => toggle(p)}>{isCollapsed ? '▸' : '▾'} {k.name}</span>
              )}
            </div>
            {k.file && jobs[k.file.path] && (
              <div className="frow" style={{ paddingLeft: depth * 16 + 16 }}><JobProgress jobId={jobs[k.file.path]} /></div>
            )}
            {!k.file && !isCollapsed && (
              <Node node={k} path={p} depth={depth + 1} collapsed={collapsed} toggle={toggle} onReindex={onReindex} jobs={jobs} />
            )}
          </div>
        );
      })}
    </>
  );
}

export default function Files() {
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [err, setErr] = useState('');
  const [scanJob, setScanJob] = useState('');
  const [jobs, setJobs] = useState<Record<string, string>>({});
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  const load = useCallback(() => {
    api.get<FileEntry[]>('/files').then(setFiles).catch((e) => setErr(String(e)));
  }, []);
  useEffect(load, [load]);

  const tree = useMemo(() => buildTree(files), [files]);

  const scan = async () => {
    const r = await api.post<{ job_id: string }>('/scan').catch((e) => { setErr(String(e)); return null; });
    if (r) setScanJob(r.job_id);
  };
  const reindex = async (f: FileEntry) => {
    const r = await api.post<{ job_id: string }>('/files/reindex', { path: f.path }).catch((e) => { setErr(String(e)); return null; });
    if (r) setJobs((j) => ({ ...j, [f.path]: r.job_id }));
  };
  const toggle = (p: string) =>
    setCollapsed((c) => { const n = new Set(c); if (n.has(p)) n.delete(p); else n.add(p); return n; });

  return (
    <div className="page">
      <div className="bar-row">
        <h1>Files</h1>
        <span className="dim">{files.length}</span>
        <button className="btn primary" onClick={scan} disabled={!!scanJob}>scan folder</button>
        {err && <span className="err">{err}</span>}
      </div>
      {scanJob && <JobProgress jobId={scanJob} onDone={() => { setScanJob(''); load(); }} />}
      <div className="filetree">
        {!!files.length && <Node node={tree} path="" depth={0} collapsed={collapsed} toggle={toggle} onReindex={reindex} jobs={jobs} />}
        {!files.length && <p className="dim">No files reported yet — run a scan.</p>}
      </div>
    </div>
  );
}
