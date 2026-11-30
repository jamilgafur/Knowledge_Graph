import { lazy, Suspense, useEffect, useState } from 'react';
import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { api, getProject, setProject, Project } from './api';

// Routes are lazy: each page ships as its own chunk and the first paint only loads
// the shell + the active page instead of all ten.
const Graph = lazy(() => import('./pages/Graph'));
const Review = lazy(() => import('./pages/Review'));
const Notes = lazy(() => import('./pages/Notes'));
const NoteDetail = lazy(() => import('./pages/NoteDetail'));
const Search = lazy(() => import('./pages/Search'));
const Chat = lazy(() => import('./pages/Chat'));
const Tags = lazy(() => import('./pages/Tags'));
const Files = lazy(() => import('./pages/Files'));
const Audit = lazy(() => import('./pages/Audit'));
const Settings = lazy(() => import('./pages/Settings'));

const LINKS: [string, string][] = [
  ['/graph', 'Graph'],
  ['/review', '🔥 Review'],
  ['/notes', 'Notes'],
  ['/search', 'Search'],
  ['/chat', 'Chat'],
  ['/tags', 'Tags'],
  ['/files', 'Files'],
  ['/audit', 'Audit'],
  ['/settings', 'Settings'],
];

export default function App() {
  const [ok, setOk] = useState<boolean | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  useEffect(() => {
    api.get<{ ok: boolean }>('/health').then((h) => setOk(h.ok)).catch(() => setOk(false));
    api.get<Project[]>('/projects').then(setProjects).catch(() => {});
  }, []);

  const switchProject = (slug: string) => {
    if (slug === '__new__') {
      const name = window.prompt('New project slug (a-z0-9-):');
      if (!name) return;
      const display = name.trim();
      const clean = display.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32);
      if (!clean) { window.alert('Slug needs at least one letter or digit (a-z0-9).'); return; }
      api.post('/projects', { slug: clean, display_name: display })
        .then(() => { setProject(clean); window.location.reload(); })
        .catch((e) => window.alert(String(e)));
      return;
    }
    setProject(slug);
    window.location.reload();
  };

  return (
    <div className="layout">
      <aside className="side">
        <div className="brand">
          <NavLink to="/graph">◈ second brain</NavLink>
          <span className={`dot ${ok === null ? '' : ok ? 'ok' : 'bad'}`} title={ok === false ? 'API unreachable' : 'API healthy'} />
        </div>
        <div className="userpick">
          <select value={getProject()} onChange={(e) => switchProject(e.target.value)} title="Active project — each project is its own knowledge graph">
            {projects.map((p) => <option key={p.slug} value={p.slug}>{p.display_name || p.slug}</option>)}
            <option value="__new__">+ new project…</option>
          </select>
        </div>
        <nav>
          {LINKS.map(([to, label]) => (
            <NavLink key={to} to={to} className={({ isActive }) => (isActive ? 'active' : '')}>{label}</NavLink>
          ))}
        </nav>
      </aside>
      <main className="main">
        <Suspense fallback={<p className="dim">loading…</p>}>
          <Routes>
            <Route path="/" element={<Navigate to="/graph" replace />} />
            <Route path="/graph" element={<Graph />} />
            <Route path="/review" element={<Review />} />
            <Route path="/notes" element={<Notes />} />
            <Route path="/notes/:slug" element={<NoteDetail />} />
            <Route path="/search" element={<Search />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/tags" element={<Tags />} />
            <Route path="/files" element={<Files />} />
            <Route path="/audit" element={<Audit />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="*" element={<p className="dim">Not found.</p>} />
          </Routes>
        </Suspense>
      </main>
    </div>
  );
}
