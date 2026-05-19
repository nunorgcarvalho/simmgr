import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { DetailCard } from "../components/DetailCard";
import { openProjectFile } from "../navigation";
import type { Navigate } from "../navigation";

export function AttemptsPage({ initialAttemptId, initialRunId, navigate }: { initialAttemptId?: string; initialRunId?: string; navigate?: Navigate }) {
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState(initialRunId ?? "");
  const [detailInput, setDetailInput] = useState(initialAttemptId ?? "");
  const [detailId, setDetailId] = useState(initialAttemptId ?? "");
  const attempts = useQuery({ queryKey: ["attempts", status, search], queryFn: () => api.attempts({ status, search, limit: 1000 }) });
  const detail = useQuery({
    queryKey: ["attempt", detailId],
    queryFn: () => api.attempt(detailId),
    enabled: Boolean(detailId),
    retry: false
  });
  const loadAttempt = (attemptId: string) => {
    setDetailInput(attemptId);
    setDetailId(attemptId);
  };
  return (
    <section className="page">
      <div className="page-title"><h2>Attempts</h2><p>Inspect execution attempts, Slurm metadata, resource usage, and failure reasons.</p></div>
      <div className="toolbar">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {["any", "not_succeeded", "submitted", "running", "succeeded", "failed_oom", "failed_timeout", "failed_node", "failed_simulator_error", "failed_unknown"].map((s) => <option key={s}>{s}</option>)}
        </select>
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search attempt, run, plan, group, Slurm IDs..." />
      </div>
      <div className="grid detail-layout">
        <article className="card"><DataTable
          rows={attempts.data?.rows ?? []}
          onSelect={(row) => loadAttempt(String(row.attempt_id ?? ""))}
          navigate={navigate}
          maxRows={1000}
          disableAutoLinksFor={["run_id"]}
          onCellClick={(row, column) => {
            if (column === "run_id") {
              setSearch(String(row.run_id ?? ""));
              return true;
            }
            return false;
          }}
        /></article>
        <aside className="card sticky-detail">
          <h3>Attempt detail</h3>
          <div className="detail-lookup">
            <input
              className="detail-input"
              value={detailInput}
              onChange={(e) => setDetailInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") setDetailId(detailInput.trim());
              }}
              placeholder="Paste or type an attempt_id"
            />
            <button className="secondary-button" onClick={() => setDetailId(detailInput.trim())}>Lookup</button>
          </div>
          {detail.isFetching && <p className="muted">Loading attempt detail...</p>}
          {detail.isError && <pre>{String(detail.error)}</pre>}
          {!detail.isError && (
            detail.data ? (
              <div className="detail-stack">
                <DetailCard
                  title="Attempt"
                  row={detail.data}
                  columns={["attempt_id", "status", "run_id", "plan_id", "group_id", "array_id", "slurm_job_id", "attempt", "exit_reason"]}
                />
                {Boolean(detail.data.run_id) && <button className="secondary-button" onClick={() => navigate?.("runs", { runId: String(detail.data?.run_id) })}>Open run</button>}
                {Boolean(detail.data.attempt_log_path) && <button className="secondary-button" onClick={() => openProjectFile(String(detail.data?.attempt_log_path))}>Attempt log</button>}
                <DetailCard
                  title="Resources"
                  row={detail.data}
                  columns={["allocated_time_minutes", "allocated_ram_gb", "allocated_cpus", "elapsed_seconds", "max_rss_gb", "max_rss_source", "slurm_state", "slurm_elapsed_seconds"]}
                />
                <DetailCard
                  title="Logs and Outputs"
                  row={detail.data}
                  columns={["attempt_log_path", "stdout_path", "stderr_path", "output_dir"]}
                />
              </div>
            ) : (
              <p className="muted">Click an attempt, or type an attempt_id and press Enter.</p>
            )
          )}
        </aside>
      </div>
    </section>
  );
}
