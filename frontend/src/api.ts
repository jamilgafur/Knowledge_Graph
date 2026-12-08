// Tiny fetch wrapper; backend serves API and frontend on the same origin.
const BASE = '/api';

// Identity tagging (not auth — see SECURITY.md): the active project rides in a header.
// A project is an isolated brain (own notes, tags, graph, chats). 'brain.user' is the legacy key.
const PROJECT_KEY = 'brain.project';
export const getProject = () =>
  localStorage.getItem(PROJECT_KEY) || localStorage.getItem('brain.user') || 'default';
export const setProject = (slug: string) => localStorage.setItem(PROJECT_KEY, slug);

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(BASE + path, {
    method,
    headers: {
      'X-Brain-Project': getProject(),
      'X-Brain-User': getProject(), // legacy header name, same value
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const detail = await res.json().then((b) => b?.detail).catch(() => undefined);
    throw new Error(`${method} ${path} → ${res.status}${detail ? `: ${detail}` : ''}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  get: <T>(path: string) => req<T>('GET', path),
  post: <T>(path: string, body?: unknown) => req<T>('POST', path, body),
  put: <T>(path: string, body?: unknown) => req<T>('PUT', path, body),
  del: <T>(path: string) => req<T>('DELETE', path),
};

export interface Job { id: string; kind: string; status: string; progress: number; error?: string }
export interface Project { slug: string; display_name: string }
export interface Folder { id: number; user_slug: string; name: string; root: string; last_scan_at: string | null }
export interface FileEntry { path: string; type: string; size: number; status: 'new' | 'indexed' | 'changed' | 'stale'; sha256: string; folder_id: number; folder: string; note_slug?: string }
export interface NoteListItem { slug: string; title: string; summary: string; tags: string[]; created_at: string; level: 0 | 1; parent: string | null }
export interface NoteTag { name: string; confidence: number; rationale: string; actor: string }
export interface NoteDetail {
  slug: string; title: string; summary: string; body_md: string;
  level: 0 | 1;
  parent: { slug: string; title: string } | null;
  children: { slug: string; title: string; summary: string }[];
  tags: NoteTag[];
  backlinks: { slug: string; title: string; kind: string }[];
  source: { path: string; page_count: number; sha256: string };
}
export interface GraphData {
  nodes: { id: string; title: string; tags: string[]; degree: number; level: 0 | 1; parent: string | null; date?: string; validation?: string }[];
  links: { source: string; target: string; kind: string; weight: number }[]; // kind: base kinds + dynamic typed predicates
}
export interface Community { label: string; summary: string; size: number; members: string[] }
export interface Neighborhood {
  nodes: { slug: string; title: string; hops: number }[];
  triplets: string; // Markdown relation lines with evidence quotes
  edge_count: number;
}
export interface PathResult {
  hops: number;
  steps: { slug: string; title: string; via: string | null; weight: number | null }[];
}
export interface SearchResult { note_slug: string; title: string; snippet: string; page: number; path: string; score: number; signals: string[] }
export interface Tag { name: string; description: string; created_by: 'user' | 'model'; note_count: number; pending_count: number }
export interface Citation { n: number; note_slug: string; path: string; page: number; snippet: string }
export interface ChatResponse { session_id: string; answer: string; citations: Citation[] }
export interface AuditData { rows: AuditRow[]; total: number }
export interface AuditRow { id: number; ts: string; actor: string; action: string; subject: string; payload: unknown }
export interface Settings {
  models: { chat: string; embed: string }; threshold_vector_hit: number; threshold_semantic_edge: number;
  retag_shortlist: number; scan_interval_sec: number; scan_batch_limit: number; refine_on_ingest: boolean;
}
export interface Stats { files: number; notes: number; chunks: number; tags: number; edges: number; llm_runs: number; audit_events: number }
// Not in the stated contract — assumed list endpoint so pending proposals can be rendered.
export interface Proposal { note_slug: string; name: string; confidence?: number; rationale?: string }

export const drill = (slugs: string[]) => api.post<{ job_id: string }>('/notes/drill', { slugs });

// multipart upload — req() JSON-encodes, so this one speaks FormData directly
export const uploadFile = async (file: File) => {
  const fd = new FormData();
  fd.append('file', file);
  let res: Response;
  try {
    res = await fetch(`${BASE}/files/upload`, {
      method: 'POST',
      headers: { 'X-Brain-Project': getProject(), 'X-Brain-User': getProject() },
      body: fd,
    });
  } catch {
    // fetch rejects only when the exchange never completes (connection dropped/refused,
    // or the file stream broke) — nothing reached the server, so say what to check.
    throw new Error(`upload of "${file.name}" never reached the server — connection dropped. Check the server is up and the file is still available, then retry.`);
  }
  if (!res.ok) {
    const detail = await res.json().then((b) => b?.detail).catch(() => undefined);
    throw new Error(`POST /files/upload → ${res.status}${detail ? `: ${detail}` : ''}`);
  }
  return res.json() as Promise<{ job_id: string; path: string; folder_id: number }>;
};

// AI-layer review: claims (LLM-extracted relations), recurring patterns, enrichment.
export interface Claim {
  id: number; src_text: string; dst_text: string; kind: string; quote: string; confidence: number;
  source: string; src_note: number | null; dst_note: number | null;
  src_slug: string | null; src_title: string | null; dst_slug: string | null; dst_title: string | null;
  match_kind: string; status: string;
}
export interface PatternRow { key: string; label: string; support: number; examples: string[] }
export interface ExternalConcept {
  id: number; term: string; source: string; url: string; summary: string;
  note_id: number | null; note_title: string | null; match_kind: string; status: string;
}
export const claimsList = (status = 'proposed') => api.get<Claim[]>(`/claims?status=${status}`);
export const confirmClaim = (id: number, body: { src?: string; dst?: string } = {}) =>
  api.post<{ id: number; status: string }>(`/claims/${id}/confirm`, body);
export const rejectClaim = (id: number) =>
  api.post<{ id: number; status: string }>(`/claims/${id}/reject`, {});
export const patternsList = () => api.get<PatternRow[]>('/patterns');
export const enrichmentList = () => api.get<ExternalConcept[]>('/enrichment');
export const runEnrichment = () => api.post<{ job_id: string }>('/enrichment', {});

// Refinement phase: each note validated against its source text; a refined summary
// (source-supported statements only) is staged until the user accepts it.
export interface ValidationIssue { statement: string; problem: string; evidence: string }
export interface Validation {
  id: number; note_id: number; verdict: 'validated' | 'questionable' | 'refuted';
  issues: ValidationIssue[]; refined_summary: string; model: string;
  status: 'proposed' | 'applied' | 'rejected'; created_at: string;
  slug?: string; title?: string; // present on queue rows
}
export const validationsList = (verdict = '') =>
  api.get<{ rows: Validation[] }>(`/validations${verdict ? `?verdict=${verdict}` : ''}`);
export const noteValidation = (slug: string) => api.get<Validation>(`/notes/${encodeURIComponent(slug)}/validation`);
export const validateNow = (slug: string) =>
  api.post<Validation | { skipped: string }>(`/notes/${encodeURIComponent(slug)}/validate`, {});
export const acceptValidation = (id: number) => api.post<{ ok: boolean; note: string }>(`/validations/${id}/accept`, {});
export const rejectValidation = (id: number) => api.post<{ ok: boolean }>(`/validations/${id}/reject`, {});
export const refineNow = () => api.post<{ job_id: string }>('/refine', {});

// Swipe review of tag suggestions.
export interface ReviewCard {
  note: { slug: string; title: string; summary: string; level: 0 | 1; tags: string[]; pending_tags: string[] };
  suggestion: { name: string; reason: string; source: 'proposal' | 'llm' };
}
export interface ReviewBody { note_slug: string; suggestion: string; reason: string; action: 'accept' | 'reject' }
export interface ReviewRow { id: number; ts: string; note_slug: string; suggestion: string; reason: string; action: 'accept' | 'reject'; undone: 0 | 1 }

export const nextCard = (exclude: string[]) =>
  api.get<ReviewCard | { empty: true }>(`/review/next${exclude.length ? `?exclude=${exclude.map(encodeURIComponent).join(',')}` : ''}`);
export const reviewSwipe = (body: ReviewBody) => api.post<{ ok: boolean; tag: string }>('/review', body);
export const reviewUndo = () =>
  api.post<{ ok: boolean; undone?: string; note?: string; action?: string; message?: string }>('/review/undo', {});
export const reviewHistory = (limit = 50, offset = 0) =>
  api.get<{ rows: ReviewRow[]; total: number }>(`/review/history?limit=${limit}&offset=${offset}`);

// Past chats — the API keeps every session, the Chat page can return to any of them.
export interface ChatSession { id: string; created_at: string; messages: number; last_at: string }
export interface ChatSessionDetail {
  id: string;
  messages: { role: 'user' | 'assistant'; content: string; citations: Citation[] }[];
}
export const chatSessions = () => api.get<ChatSession[]>('/chat/sessions');
export const chatSession = (sid: string) => api.get<ChatSessionDetail>(`/chat/sessions/${sid}`);

// LLM-assisted file organization: propose destinations, then copy into organized/.
export interface OrganizeProposal { id: number; src_path: string; dst_path: string; rationale: string; status: string }
export const organizeProposals = () => api.get<OrganizeProposal[]>('/organize/proposals');
export const organizePropose = (count = 25) =>
  api.post<{ proposals: number }>(`/organize/propose?count=${count}`);
export const organizeApply = (ids: number[]) =>
  api.post<{ job_id: string }>('/organize/apply', ids.length ? { ids } : {});
export const organizeReject = (pid: number) => api.post<{ ok: boolean }>(`/organize/proposals/${pid}/reject`, {});

// Jobs: cancel a queued/running one, and the self-evolution passes on demand.
export const cancelJob = (id: string) => api.post<{ ok: boolean }>(`/jobs/${id}/cancel`, {});
export const consolidateNow = () => api.post<{ job_id: string }>('/graph/consolidate');

export const fmtSize = (n: number) =>
  n < 1024 ? `${n} B` : n < 1 << 20 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
