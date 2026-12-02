import { ChangeEvent, useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  api, FileEntry, fmtSize, Folder, organizeApply, organizeProposals, organizePropose,
  organizeReject, OrganizeProposal, uploadFile,
} from '../api';
import JobProgress from '../components/JobProgress';

interface TNode { name: string; kids: Map<string, TNode>; file?: FileEntry }

function buildTree(files: FileEntry[], multi: boolean): TNode {
  const root: TNode = { name: '', kids: new Map() };
  for (const f of files) {
    // same relpath in two folders must stay distinct — prefix the folder name
    const parts = multi
      ? [f.folder, ...f.path.split('/').filter(Boolean)]
      : f.path.split('/').filter(Boolean);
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
                  <span className="dim small">{k.file.folder}</span>
                  <span className="dim small">{k.file.type}</span>
                  <span className="dim small num">{fmtSize(k.file.size)}</span>
                  <span className={`badge st-${k.file.status}`}>{k.file.status}</span>
                  <span className="dim small mono" title={k.file.sha256}>{k.file.sha256.slice(0, 8)}</span>
                  <button className="btn" onClick={() => onReindex(k.file!)} disabled={!!jobs[`${k.file!.folder_id}:${k.file!.path}`]}>reindex</button>
                </>
              ) : (
                <span
                  className="fname dir"
                  role="button"
                  tabIndex={0}
                  aria-expanded={!isCollapsed}
                  onClick={() => toggle(p)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(p); }
                  }}
                >
                  {isCollapsed ? '▸' : '▾'} {k.name}
                </span>
              )}
            </div>
            {k.file && jobs[`${k.file.folder_id}:${k.file.path}`] && (
              <div className="frow" style={{ paddingLeft: depth * 16 + 16 }}>
                <JobProgress jobId={jobs[`${k.file.folder_id}:${k.file.path}`]} />
              </div>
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
  const [folders, setFolders] = useState<Folder[]>([]);
  const [folder, setFolder] = useState('');
  const [dups, setDups] = useState<Set<string>>(new Set());
  const [showDups, setShowDups] = useState(false);
  const [err, setErr] = useState('');
  const [scanJob, setScanJob] = useState('');
  const [jobs, setJobs] = useState<Record<string, string>>({});
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [uploads, setUploads] = useState<Record<string, string>>({});
  const [proposals, setProposals] = useState<OrganizeProposal[]>([]);
  const [orgBusy, setOrgBusy] = useState(false);
  const [orgJob, setOrgJob] = useState('');

  const load = useCallback(() => {
    api.get<FileEntry[]>(`/files${folder ? `?folder_id=${folder}` : ''}`).then(setFiles).catch((e) => setErr(String(e)));
    api.get<{ sha256: string }[]>('/files/duplicates')
      .then((g) => setDups(new Set(g.map((d) => d.sha256))))
      .catch(() => {});
  }, [folder]);
  const loadProposals = useCallback(() => {
    organizeProposals().then(setProposals).catch(() => {});
  }, []);
  useEffect(load, [load]);
  useEffect(loadProposals, [loadProposals]);
  useEffect(() => { api.get<Folder[]>('/folders').then(setFolders).catch(() => {}); }, []);

  const shown = useMemo(
    () => (showDups ? files.filter((f) => dups.has(f.sha256)) : files),
    [files, dups, showDups],
  );
  const tree = useMemo(
    () => buildTree(shown, new Set(shown.map((f) => f.folder)).size > 1),
    [shown],
  );
  // file states as one segmented bar — the page's health at a glance, no reading
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    files.forEach((f) => { c[f.status] = (c[f.status] || 0) + 1; });
    return c;
  }, [files]);
  const STATES = ['indexed', 'new', 'changed', 'stale'] as const;

  const scan = async () => {
    setErr('');
    const r = await api.post<{ job_id: string }>('/scan').catch((e) => { setErr(String(e)); return null; });
    if (r) setScanJob(r.job_id);
  };
  const reindex = async (f: FileEntry) => {
    setErr('');
    const r = await api.post<{ job_id: string }>('/files/reindex', { path: f.path, folder_id: f.folder_id })
      .catch((e) => { setErr(String(e)); return null; });
    if (r) setJobs((j) => ({ ...j, [`${f.folder_id}:${f.path}`]: r.job_id }));
  };
  const upload = async (e: ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files ?? []);
    e.target.value = '';
    setErr('');
    for (const f of picked) {
      try {
        const r = await uploadFile(f);
        setUploads((u) => ({ ...u, [f.name]: r.job_id }));
      } catch (ex) {
        setErr(String(ex));
      }
    }
    load();
  };
  const suggest = async () => {
    setErr('');
    setOrgBusy(true);
    try {
      await organizePropose();
      loadProposals();
    } catch (ex) {
      setErr(String(ex));
    } finally {
      setOrgBusy(false);
    }
  };
  const applyOrg = async (ids: number[]) => {
    setErr('');
    const r = await organizeApply(ids).catch((e) => { setErr(String(e)); return null; });
    if (r) setOrgJob(r.job_id);
  };
  const rejectOrg = async (id: number) => {
    setErr('');
    await organizeReject(id).catch((e) => setErr(String(e)));
    loadProposals();
  };
  const toggle = (p: string) =>
    setCollapsed((c) => { const n = new Set(c); if (n.has(p)) n.delete(p); else n.add(p); return n; });

  return (
    <div className="page">
      <div className="bar-row">
        <h1>Files</h1>
        <span className="dim">{shown.length}</span>
        <select value={folder} onChange={(e) => setFolder(e.target.value)}>
          <option value="">all folders</option>
          {folders.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
        </select>
        {dups.size > 0 && (
          <button className={`btn ${showDups ? 'primary' : ''}`} onClick={() => setShowDups((v) => !v)}>
            {dups.size} duplicate{dups.size > 1 ? 's' : ''}
          </button>
        )}
        <button className="btn primary" onClick={scan} disabled={!!scanJob}>scan</button>
        <label className="btn">
          upload
          <input type="file" multiple hidden onChange={upload} />
        </label>
        {err && <span className="err">{err}</span>}
      </div>
      {scanJob && <JobProgress jobId={scanJob} onDone={() => { setScanJob(''); load(); }} />}
      {Object.entries(uploads).map(([name, jobId]) => (
        <JobProgress key={jobId} jobId={jobId} onDone={() => {
          setUploads((u) => { const n = { ...u }; delete n[name]; return n; });
          load();
        }} />
      ))}
      {!!files.length && (
        <div>
          <div className="flowbar">
            {STATES.map((st) =>
              counts[st] ? (
                <i key={st} className={`fb-${st}`} style={{ width: `${(counts[st] / files.length) * 100}%` }} />
              ) : null,
            )}
          </div>
          <div className="flow-legend">
            {STATES.filter((st) => counts[st]).map((st) => (
              <span key={st}><b className={`fb-${st}`} />{counts[st]} {st}</span>
            ))}
          </div>
        </div>
      )}
      <div className="filetree">
        {!!shown.length && <Node node={tree} path="" depth={0} collapsed={collapsed} toggle={toggle} onReindex={reindex} jobs={jobs} />}
        {!shown.length && <p className="dim">No files reported yet — run a scan.</p>}
      </div>

      <section className="panel">
        <h3>Organize</h3>
        <p className="dim small">
          Let the model suggest an organized folder for each unorganized file. Applying copies
          the files into this project's organized/ tree — the sources are never touched.
        </p>
        <div className="bar-row">
          <button className="btn" onClick={suggest} disabled={orgBusy}>
            {orgBusy ? 'suggesting… (one LLM call per file)' : 'suggest folders'}
          </button>
          {!!proposals.length && (
            <button className="btn primary" onClick={() => applyOrg([])}>apply all ({proposals.length})</button>
          )}
          {orgJob && <JobProgress jobId={orgJob} onDone={() => { setOrgJob(''); loadProposals(); }} />}
        </div>
        {proposals.map((p) => (
          <div className="rel" key={p.id}>
            <span className="mono small break">{p.src_path}</span>
            <span className="dim">→</span>
            <span className="mono small">{p.dst_path}</span>
            <span className="dim small grow">{p.rationale}</span>
            <button className="btn" onClick={() => applyOrg([p.id])}>apply</button>
            <button className="btn danger" onClick={() => rejectOrg(p.id)}>reject</button>
          </div>
        ))}
        {!proposals.length && <p className="dim small">No pending proposals.</p>}
      </section>
    </div>
  );
}
