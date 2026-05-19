import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import type { Navigate } from "../navigation";

export function LogViewer({ logs, navigate }: { logs: Row[]; navigate?: Navigate }) {
  const [selected, setSelected] = useState<Row | null>(logs[0] ?? null);
  const [viewingName, setViewingName] = useState("");
  const [tail, setTail] = useState(true);
  const [pretty, setPretty] = useState(true);
  const mutation = useMutation({
    mutationFn: (path: string) => api.readLog({ path, tail, pretty_jsonl: pretty, max_lines: 400 })
  });
  const readPath = (path: string, label: string) => {
    setViewingName(label);
    mutation.mutate(path);
  };
  const select = (log: Row) => {
    setSelected(log);
    readPath(String(log.path), String(log.name));
  };
  return (
    <div className="split">
      <div className="panel">
        <div className="toolbar">
          <label><input type="checkbox" checked={tail} onChange={(e) => setTail(e.target.checked)} /> tail</label>
          <label><input type="checkbox" checked={pretty} onChange={(e) => setPretty(e.target.checked)} /> pretty JSONL</label>
        </div>
        <div className="log-list">
          {logs.map((log) => (
            <button key={String(log.path)} className={selected?.path === log.path ? "selected" : ""} onClick={() => select(log)}>
              <b>{String(log.name)}</b>
            </button>
          ))}
        </div>
      </div>
      <div className="log-detail-stack">
        {selected?.kind === "attempt" && <AttemptLogDetails log={selected} navigate={navigate} readPath={readPath} />}
        {viewingName && <p className="muted">Viewing {viewingName}</p>}
        <pre className="log-view">{mutation.data?.text ?? "Choose a log file to read it."}</pre>
      </div>
    </div>
  );
}

function AttemptLogDetails({ log, navigate, readPath }: { log: Row; navigate?: Navigate; readPath: (path: string, label: string) => void }) {
  return (
    <article className="detail-card attempt-log-card">
      <h4>Attempt details</h4>
      <div className="log-actions">
        {Boolean(log.attempt_id) && <button className="link-button" onClick={() => navigate?.("attempts", { attemptId: String(log.attempt_id) })}>{String(log.attempt_id)}</button>}
        {Boolean(log.plan_id) && <button className="link-button" onClick={() => navigate?.("plans", { planId: String(log.plan_id) })}>plan {String(log.plan_id)}</button>}
        {Boolean(log.group_log_path) ? <button className="link-button" onClick={() => readPath(String(log.group_log_path), `group ${String(log.group_id)}`)}>group {String(log.group_id)}</button> : Boolean(log.group_id) && <span>group {String(log.group_id)}</span>}
        {Boolean(log.array_id) && <span>array {String(log.array_id)}</span>}
        {Boolean(log.slurm_job_id) && <span>Slurm {String(log.slurm_job_id)}</span>}
      </div>
      <div className="log-actions">
        {Boolean(log.stdout_path) && <button className="secondary-button" onClick={() => readPath(String(log.stdout_path), "Slurm stdout")}>Slurm .out</button>}
        {Boolean(log.stderr_path) && <button className="secondary-button" onClick={() => readPath(String(log.stderr_path), "Slurm stderr")}>Slurm .err</button>}
      </div>
    </article>
  );
}
