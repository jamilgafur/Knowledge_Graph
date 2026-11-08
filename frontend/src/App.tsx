import { useEffect, useState } from 'react';
import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { api } from './api';
import Graph from './pages/Graph';
import Review from './pages/Review';
import Notes from './pages/Notes';
import NoteDetail from './pages/NoteDetail';
import Search from './pages/Search';
import Chat from './pages/Chat';
import Tags from './pages/Tags';
import Files from './pages/Files';
import Audit from './pages/Audit';
import Settings from './pages/Settings';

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
  useEffect(() => {
    api.get<{ ok: boolean }>('/health').then((h) => setOk(h.ok)).catch(() => setOk(false));
  }, []);

  return (
    <div className="layout">
      <aside className="side">
        <div className="brand">
          <NavLink to="/graph">◈ second brain</NavLink>
          <span className={`dot ${ok === null ? '' : ok ? 'ok' : 'bad'}`} title={ok === false ? 'API unreachable' : 'API healthy'} />
        </div>
        <nav>
          {LINKS.map(([to, label]) => (
            <NavLink key={to} to={to} className={({ isActive }) => (isActive ? 'active' : '')}>{label}</NavLink>
          ))}
        </nav>
      </aside>
      <main className="main">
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
      </main>
    </div>
  );
}
