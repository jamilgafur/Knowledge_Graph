import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  acceptValidation, Claim, ExternalConcept, PatternRow, claimsList, confirmClaim, enrichmentList,
  patternsList, refineNow, rejectClaim, rejectValidation, runEnrichment, Validation, validationsList,
} from '../api';
import JobProgress from '../components/JobProgress';

// The AI layer, reviewed by hand: notes whose synthesis failed validation against their
// source (refinement queue), claims the LLM extracted but could not bridge to notes with
// certainty (proposed), relation chains that recur across documents, and the external
// concept layer (Wikipedia) bridged to notes.
export default function Claims() {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [patterns, setPatterns] = useState<PatternRow[]>([]);
  const [external, setExternal] = useState<ExternalConcept[]>([]);
  const [vals, setVals] = useState<Validation[]>([]);
  const [jobId, setJobId] = useState('');
  const [refineJob, setRefineJob] = useState('');
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    claimsList().then(setClaims).catch((e) => setErr(String(e)));
    patternsList().then(setPatterns).catch(() => setPatterns([]));
    enrichmentList().then(setExternal).catch(() => setExternal([]));
    validationsList()
      .then((d) =>
        setVals(d.rows.filter((v) => v.verdict !== 'validated' || (v.status === 'proposed' && !!v.refined_summary))),
      )
      .catch(() => setVals([]));
  }, []);
  useEffect(load, [load]);

  const resolve = async (v: Validation, action: 'accept' | 'reject') => {
    const run = action === 'accept' ? acceptValidation(v.id) : rejectValidation(v.id);
    await run.catch((e) => setErr(String(e)));
    load();
  };

  const confirm = async (c: Claim) => {
    // an unresolved endpoint gets a note title/slug from the user; resolved ones confirm as-is
    const body: { src?: string; dst?: string } = {};
    if (!c.src_note) {
      const v = window.prompt(`Note for "${c.src_text}" (title or slug):`, c.src_text);
      if (!v) return;
      body.src = v.trim();
    }
    if (!c.dst_note) {
      const v = window.prompt(`Note for "${c.dst_text}" (title or slug):`, c.dst_text);
      if (!v) return;
      body.dst = v.trim();
    }
    await confirmClaim(c.id, body).catch((e) => setErr(String(e)));
    load();
  };

  const reject = async (c: Claim) => {
    await rejectClaim(c.id).catch((e) => setErr(String(e)));
    load();
  };

  return (
    <div className="page">
      <div className="bar-row"><h1>AI layer</h1>{err && <span className="err">{err}</span>}</div>
      <p className="dim">
        Model-extracted facts stay separate until they are bridged to real notes — confirm
        to join the graph, reject to drop. Nothing here is an established fact yet.
      </p>

      <section className="panel">
        <div className="bar-row">
          <h3>Refinement — needs review ({vals.length})</h3>
          <button className="btn" onClick={async () => {
            const r = await refineNow().catch((e) => { setErr(String(e)); return null; });
            if (r) setRefineJob(r.job_id);
          }}>validate unvalidated notes</button>
        </div>
        {refineJob && <JobProgress jobId={refineJob} onDone={() => { setRefineJob(''); load(); }} />}
        <p className="dim small">
          The refinement phase checks every synthesized note against its source text. Notes
          with problems — or a staged refined summary waiting for your OK — wait here; the
          summary lands only when you apply it.
        </p>
        {!vals.length && <p className="dim">Nothing needs attention.</p>}
        {vals.map((v) => (
          <div className="rel" key={v.id}>
            <Link to={`/notes/${v.slug}`}>{v.title || v.slug}</Link>
            <span className={`chip ${v.verdict === 'refuted' ? 'chip-bad' : v.verdict === 'validated' ? 'chip-ok' : 'chip-warn'}`}>
              {v.verdict}
            </span>
            <span className="dim small grow">{v.issues.map((i) => `${i.problem}: ${i.statement}`).join(' · ')}</span>
            {v.status === 'proposed' && v.refined_summary && (
              <>
                <button className="btn primary" onClick={() => resolve(v, 'accept')}>apply refined</button>
                <button className="btn" onClick={() => resolve(v, 'reject')}>dismiss</button>
              </>
            )}
          </div>
        ))}
      </section>

      <section className="panel">
        <h3>Claim review queue ({claims.length})</h3>
        {!claims.length && <p className="dim">Nothing to review.</p>}
        <table className="table">
          <thead>
            <tr><th>subject</th><th>relation</th><th>object</th><th>match</th><th>source</th><th /></tr>
          </thead>
          <tbody>
            {claims.map((c) => (
              <tr key={c.id}>
                <td>{c.src_slug ? <Link to={`/notes/${c.src_slug}`}>{c.src_text}</Link> : c.src_text}</td>
                <td><span className="chip">{c.kind}</span></td>
                <td>{c.dst_slug ? <Link to={`/notes/${c.dst_slug}`}>{c.dst_text}</Link> : c.dst_text}</td>
                <td className="dim small">{c.match_kind || 'unresolved'}</td>
                <td className="dim small">{c.source}{c.quote ? ` — “${c.quote.slice(0, 80)}”` : ''}</td>
                <td className="num">
                  <button className="btn primary" onClick={() => confirm(c)}>confirm</button>{' '}
                  <button className="btn danger" onClick={() => reject(c)}>reject</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h3>Recurring patterns</h3>
        <p className="dim small">Relation chains seen in several documents — weak signals worth a look.</p>
        {!patterns.length && <p className="dim">None yet (mined on every evolve pass).</p>}
        {patterns.map((p) => (
          <div className="bar-row" key={p.key}>
            <span className="chip">{p.label}</span>
            <span className="dim small grow">{p.support} documents · {p.examples.join(', ')}</span>
          </div>
        ))}
      </section>

      <section className="panel">
        <div className="bar-row">
          <h3>External concepts</h3>
          <button className="btn" onClick={async () => {
            const r = await runEnrichment().catch((e) => { setErr(String(e)); return null; });
            if (r) setJobId(r.job_id);
          }}>enrich now</button>
        </div>
        {jobId && <JobProgress jobId={jobId} onDone={() => { setJobId(''); load(); }} />}
        {!external.length && <p className="dim">Nothing fetched yet.</p>}
        <table className="table">
          <thead>
            <tr><th>term</th><th>summary</th><th>bridged note</th></tr>
          </thead>
          <tbody>
            {external.map((e) => (
              <tr key={e.id}>
                <td>{e.url ? <a href={e.url} target="_blank" rel="noreferrer">{e.term}</a> : e.term}</td>
                <td className="dim small">{e.summary.slice(0, 200)}</td>
                <td className="dim small">{e.note_title || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
