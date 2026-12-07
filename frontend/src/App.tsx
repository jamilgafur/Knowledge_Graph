import { lazy, Suspense, useEffect, useState } from 'react';
import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { api, getProject, setProject, Project } from './api';

// Routes are lazy: each page ships as its own chunk and the first paint only loads
// the shell + the active page instead of all ten.
const MapPage = lazy(() => import('./pages/Map'));
const Review = lazy(() => import('./pages/Review'));
const Claims = lazy(() => import('./pages/Claims'));
const Notes = lazy(() => import('./pages/Notes'));
const NoteDetail = lazy(() => import('./pages/NoteDetail'));
const Search = lazy(() => import('./pages/Search'));
const Chat = lazy(() => import('./pages/Chat'));
const Tags = lazy(() => import('./pages/Tags'));
const Files = lazy(() => import('./pages/Files'));
const Audit = lazy(() => import('./pages/Audit'));
const Settings = lazy(() => import('./pages/Settings'));

// Sidebar nav: grouped, with a small stroke icon per page (paths drawn on a 16x16 grid).
const NAV: { label: string; links: [string, string, string][] }[] = [
  {
    label: 'Explore',
    links: [
      ['/map', 'Map', 'M8 2.5v3M4 5.5h8M4 5.5v2h8v-2M2.5 9.5h3v2h-3zM6.5 9.5h3v2h-3zM10.5 9.5h3v2h-3zM4 7.5v2M8 7.5v2M12 7.5v2'],
      ['/review', 'Review', 'M9.2 1.6 3.6 8.8H7l-.9 5.6 5.9-7.4H8.3z'],
      ['/claims', 'Claims', 'M3 2.5h7l3 3v8H3zM9.5 2.8V6h3M5.2 8.5h5.6M5.2 11h3.5'],
      ['/notes', 'Notes', 'M4 2.2h4.8L12 5.4v8.4H4zM8.8 2.4v3.2h3.2M6 8.6h4M6 11.2h4'],
      ['/search', 'Search', 'M2.8 7.2a4.4 4.4 0 1 0 8.8 0 4.4 4.4 0 0 0-8.8 0M10.4 10.4 13.6 13.6'],
      ['/chat', 'Chat', 'M2.5 3.5h11v7.5H6.8L3.7 13.4V11H2.5zM5 7.2h6'],
    ],
  },
  {
    label: 'Library',
    links: [
      ['/tags', 'Tags', 'M2.5 2.8h4.6l6.4 6.4-4.6 4.6-6.4-6.4zM5.6 5.6a.9 .9 0 1 0 1.8 0 .9 .9 0 1 0 -1.8 0'],
      ['/files', 'Files', 'M2 3.8h4.2l1.6 2.2H14v7.4H2z'],
    ],
  },
  {
    label: 'System',
    links: [
      ['/audit', 'Audit', 'M8 1.8 13.2 4v3.9c0 3-2.2 5.2-5.2 6.3-3-1.1-5.2-3.3-5.2-6.3V4zM5.9 8.1 7.4 9.6 10.3 6.7'],
      ['/settings', 'Settings', 'M2.5 4.5h11M2.5 8h11M2.5 11.5h11M5.5 3.2v2.6M10.5 6.7v2.6M7 10.2v2.6'],
    ],
  },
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
          <NavLink to="/map"><span className="brand-mark">◈</span><span>second brain</span></NavLink>
          <span className={`dot ${ok === null ? '' : ok ? 'ok' : 'bad'}`} title={ok === false ? 'API unreachable' : 'API healthy'} />
        </div>
        <div className="userpick">
          <select value={getProject()} onChange={(e) => switchProject(e.target.value)} title="Active project — each project is its own knowledge graph">
            {projects.map((p) => <option key={p.slug} value={p.slug}>{p.display_name || p.slug}</option>)}
            <option value="__new__">+ new project…</option>
          </select>
        </div>
        <nav>
          {NAV.map((g) => (
            <div key={g.label}>
              <div className="nav-label">{g.label}</div>
              {g.links.map(([to, label, icon]) => (
                <NavLink key={to} to={to} className={({ isActive }) => (isActive ? 'active' : '')}>
                  <svg className="nav-ic" viewBox="0 0 16 16" aria-hidden="true"><path d={icon} /></svg>
                  {label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      <main className="main">
        <Suspense fallback={<p className="dim">loading…</p>}>
          <Routes>
            <Route path="/" element={<Navigate to="/map" replace />} />
            <Route path="/map" element={<MapPage />} />
            <Route path="/graph" element={<Navigate to="/map" replace />} />
            <Route path="/review" element={<Review />} />
            <Route path="/claims" element={<Claims />} />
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
