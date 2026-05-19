import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { JsonBlock } from "../components/JsonBlock";

export function RunsPage() {
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [detailId, setDetailId] = useState("");
  const runs = useQuery({ queryKey: ["runs", status, search], queryFn: () => api.runs({ status, search, limit: 1000 }) });
  const detail = useQuery({
    queryKey: ["run", detailId],
    queryFn: () => api.run(detailId),
    enabled: Boolean(detailId)
  });
  const selectRun = (row: Row) => setDetailId(String(row.run_id ?? ""));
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
        <article className="card"><DataTable rows={runs.data?.rows ?? []} onSelect={selectRun} maxRows={1000} /></article>
        <aside className="card sticky-detail">
          <h3>Run detail</h3>
          <input className="detail-input" value={detailId} onChange={(e) => setDetailId(e.target.value)} placeholder="Paste or type a run_id" />
          {detail.isFetching && <p className="muted">Loading run detail...</p>}
          {detail.isError && <pre>{String(detail.error)}</pre>}
          {!detail.isError && <JsonBlock value={detail.data} fallback="Click a run to inspect it." />}
        </aside>
      </div>
    </section>
  );
}
