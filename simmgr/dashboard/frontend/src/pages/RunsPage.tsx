import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { DetailCard } from "../components/DetailCard";
import type { Navigate } from "../navigation";

export function RunsPage({ initialRunId, navigate }: { initialRunId?: string; navigate?: Navigate }) {
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [detailInput, setDetailInput] = useState(initialRunId ?? "");
  const [detailId, setDetailId] = useState(initialRunId ?? "");
  const runs = useQuery({ queryKey: ["runs", status, search], queryFn: () => api.runs({ status, search, limit: 1000 }) });
  const detail = useQuery({
    queryKey: ["run", detailId],
    queryFn: () => api.run(detailId),
    enabled: Boolean(detailId),
    retry: false
  });
  const loadRun = (runId: string) => {
    setDetailInput(runId);
    setDetailId(runId);
  };
  const selectedRun = detail.data?.run as Row | undefined;
  const selectedAttempts = detail.data?.attempts ?? [];
  return (
    <section className="page">
      <div className="page-title"><h2>Runs</h2><p>Browse logical runs, copy IDs, and inspect attempts for a selected run.</p></div>
      <div className="toolbar">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {["any", "not_succeeded", "pending", "planned", "submitted", "running", "succeeded", "failed_oom", "failed_timeout", "failed_simulator_error", "failed_unknown"].map((s) => <option key={s}>{s}</option>)}
        </select>
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search run IDs, params, manifests..." />
      </div>
      <div className="grid detail-layout">
        <article className="card"><DataTable rows={runs.data?.rows ?? []} onSelect={(row) => loadRun(String(row.run_id ?? ""))} navigate={navigate} maxRows={1000} /></article>
        <aside className="card sticky-detail">
          <h3>Run detail</h3>
          <div className="detail-lookup">
            <input
              className="detail-input"
              value={detailInput}
              onChange={(e) => setDetailInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") setDetailId(detailInput.trim());
              }}
              placeholder="Paste or type a run_id"
            />
            <button className="secondary-button" onClick={() => setDetailId(detailInput.trim())}>Lookup</button>
          </div>
          {detail.isFetching && <p className="muted">Loading run detail...</p>}
          {detail.isError && <pre>{String(detail.error)}</pre>}
          {!detail.isError && (
            detail.data ? (
              <div className="detail-stack">
                <DetailCard
                  title="Run"
                  row={selectedRun}
                  columns={["run_id", "status", "param_set_id", "replicate", "attempt_count", "best_attempt_id", "first_manifest_id", "last_manifest_id", "updated_at"]}
                />
                <DetailCard title="Parameters" row={selectedRun} columns={Object.keys(selectedRun ?? {}).filter((key) => key.startsWith("params."))} />
                <div>
                  <h4>Attempts</h4>
                  <DataTable
                    rows={selectedAttempts}
                    columns={["attempt_id", "status", "plan_id", "group_id", "array_id", "slurm_job_id", "allocated_time_minutes", "allocated_ram_gb", "elapsed_seconds", "max_rss_gb", "exit_reason"]}
                    maxRows={25}
                    navigate={navigate}
                  />
                </div>
              </div>
            ) : (
              <p className="muted">Click a run, or type a run_id and press Enter.</p>
            )
          )}
        </aside>
      </div>
    </section>
  );
}
