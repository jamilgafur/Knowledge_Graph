import { useEffect, useRef, useState } from 'react';
import { api, cancelJob, Job } from '../api';

// Polls GET /jobs/{id} until the job leaves a running-ish state.
export default function JobProgress({ jobId, onDone }: { jobId: string; onDone?: (j: Job) => void }) {
  const [job, setJob] = useState<Job | null>(null);
  const doneRef = useRef(onDone);
  doneRef.current = onDone;

  useEffect(() => {
    let stop = false;
    let timer = 0;
    const tick = async () => {
      try {
        const j = await api.get<Job>(`/jobs/${jobId}`);
        if (stop) return;
        setJob(j);
        if (['pending', 'queued', 'running'].includes(j.status)) {
          timer = window.setTimeout(tick, 800);
        } else {
          doneRef.current?.(j);
        }
      } catch { /* give up quietly */ }
    };
    tick();
    return () => { stop = true; window.clearTimeout(timer); };
  }, [jobId]);

  const pct = Math.round((job?.progress ?? 0) * 100);
  const live = !!job && ['pending', 'queued', 'running'].includes(job.status);
  return (
    <div className="job">
      <div className="job-row">
        <span className="mono dim">{job?.kind ?? 'job'}</span>
        <span>{job?.status ?? 'starting'} {pct}%</span>
        {live && (
          <button className="btn" title="stop this job at its next checkpoint"
            onClick={() => cancelJob(jobId).catch(() => {})}>cancel</button>
        )}
      </div>
      <div className="bar"><div className="bar-fill" style={{ width: `${pct}%` }} /></div>
      {job?.error && <div className="err">{job.error}</div>}
    </div>
  );
}
