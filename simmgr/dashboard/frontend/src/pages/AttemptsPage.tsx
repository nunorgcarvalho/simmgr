import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { JsonBlock } from "../components/JsonBlock";

export function AttemptsPage() {
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [detailId, setDetailId] = useState("");
  const attempts = useQuery({ queryKey: ["attempts", status, search], queryFn: () => api.attempts({ status, search, limit: 1000 }) });
  const detail = useQuery({
    queryKey: ["attempt", detailId],
    queryFn: () => api.attempt(detailId),
    enabled: Boolean(detailId)
  });
  const selectAttempt = (row: Row) => setDetailId(String(row.attempt_id ?? ""));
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
        <article className="card"><DataTable rows={attempts.data?.rows ?? []} onSelect={selectAttempt} maxRows={1000} /></article>
        <aside className="card sticky-detail">
          <h3>Attempt detail</h3>
          <input className="detail-input" value={detailId} onChange={(e) => setDetailId(e.target.value)} placeholder="Paste or type an attempt_id" />
          {detail.isFetching && <p className="muted">Loading attempt detail...</p>}
          {detail.isError && <pre>{String(detail.error)}</pre>}
          {!detail.isError && <JsonBlock value={detail.data} fallback="Click an attempt to inspect it." />}
        </aside>
      </div>
    </section>
  );
}
