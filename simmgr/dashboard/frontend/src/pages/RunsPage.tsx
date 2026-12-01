import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { DetailCard } from "../components/DetailCard";
import { openProjectFile, type Navigate } from "../navigation";

export function RunsPage({ initialRunId, navigate }: { initialRunId?: string; navigate?: Navigate }) {
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [detailInput, setDetailInput] = useState(initialRunId ?? "");
  const [detailId, setDetailId] = useState(initialRunId ?? "");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [paramFilters, setParamFilters] = useState<Record<string, RunFilterValue>>({});
  const [selectedAttempt, setSelectedAttempt] = useState<Row | null>(null);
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
    setSelectedAttempt(null);
  };
  const selectedRun = detail.data?.run as Row | undefined;
  const selectedAttempts = detail.data?.attempts ?? [];
  const runRows = runs.data?.rows ?? [];
  const filterColumns = useMemo(() => parameterFilterColumns(runRows), [runRows]);
  const filteredRows = useMemo(() => applyRunFilters(runRows, filterColumns, paramFilters), [runRows, filterColumns, paramFilters]);
  const runColumns = useMemo(() => {
    const paramColumns = filterColumns.filter((column) => column.key.startsWith("params.")).map((column) => column.key);
    return ["run_id", "status", ...paramColumns, "replicate", "attempt_count"];
  }, [filterColumns]);
  const bestAttempt = selectedAttempts.find((attempt) => attempt.attempt_id === selectedRun?.best_attempt_id) ?? selectedAttempts[0];
  return (
    <section className="page">
      <div className="page-title"><h2>Runs</h2><p>Browse logical runs, copy IDs, and inspect attempts for a selected run.</p></div>
      <div className="toolbar">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {["any", "not_succeeded", "pending", "waiting", "ready", "blocked", "submitted", "running", "succeeded", "failed_oom", "failed_timeout", "failed_simulator_error", "failed_unknown"].map((s) => <option key={s}>{s}</option>)}
        </select>
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search run IDs, params, manifests..." />
      </div>
      <div className="grid detail-layout">
        <div className="stack">
          <article className="card">
            <button className="secondary-button" onClick={() => setFiltersOpen((current) => !current)}>
              {filtersOpen ? "Hide parameter filters" : "Show parameter filters"}
            </button>
            {filtersOpen && (
              <div className="filter-panel">
                {filterColumns.map((column) => (
                  <ParameterFilter
                    key={column.key}
                    column={column}
                    value={paramFilters[column.key] ?? {}}
                    onChange={(value) => setParamFilters((current) => ({ ...current, [column.key]: value }))}
                  />
                ))}
              </div>
            )}
            <DataTable
              rows={filteredRows}
              columns={runColumns}
              onSelect={(row) => loadRun(String(row.run_id ?? ""))}
              navigate={navigate}
              maxRows={1000}
              wrapClassName="short"
            />
          </article>
          {detail.data && (
            <article className="card">
              <h3>Attempts for {detailId}</h3>
              <DataTable
                rows={selectedAttempts}
                columns={["attempt_id", "status", "attempt", "plan_id", "group_id", "array_id", "slurm_job_id", "allocated_time_minutes", "allocated_ram_gb", "elapsed_seconds", "max_rss_gb", "exit_reason"]}
                maxRows={25}
                navigate={navigate}
                onSelect={setSelectedAttempt}
              />
            </article>
          )}
        </div>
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
                {Boolean(bestAttempt?.attempt_log_path) && (
                  <button className="secondary-button" onClick={() => openProjectFile(String(bestAttempt.attempt_log_path))}>Best attempt log</button>
                )}
                <DetailCard
                  title="Run"
                  row={selectedRun}
                  columns={["run_id", "status", "param_set_id", "replicate", "attempt_count", "best_attempt_id", "first_manifest_id", "last_manifest_id", "updated_at"]}
                />
                <DetailCard title="Parameters" row={selectedRun} columns={Object.keys(selectedRun ?? {}).filter((key) => key.startsWith("params."))} labelForKey={displayParamName} />
                {selectedAttempt && (
                  <>
                    <DetailCard
                      title="Selected attempt"
                      row={selectedAttempt}
                      columns={["attempt_id", "status", "attempt", "plan_id", "group_id", "array_id", "slurm_job_id", "exit_reason"]}
                    />
                    <DetailCard
                      title="Attempt resources"
                      row={selectedAttempt}
                      columns={["allocated_time_minutes", "allocated_ram_gb", "elapsed_seconds", "max_rss_gb", "max_rss_source"]}
                    />
                  </>
                )}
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

interface FilterColumn {
  key: string;
  kind: "numeric" | "categorical";
  values: string[];
}

function parameterFilterColumns(rows: Row[]): FilterColumn[] {
  const keys = new Set<string>();
  rows.forEach((row) => Object.keys(row).forEach((key) => {
    if (key.startsWith("params.") || key === "replicate") keys.add(key);
  }));
  return [...keys].sort().map((key) => {
    const values = [...new Set(rows.map((row) => String(row[key] ?? "")).filter(Boolean))].sort();
    const numeric = values.length > 0 && values.every((value) => Number.isFinite(Number(value)));
    return { key, kind: numeric ? "numeric" : "categorical", values };
  });
}

interface RunFilterValue {
  exact?: string;
  min?: string;
  max?: string;
  values?: string[];
  range?: boolean;
  dropdown?: boolean;
}

function applyRunFilters(rows: Row[], columns: FilterColumn[], filters: Record<string, RunFilterValue>): Row[] {
  return rows.filter((row) => columns.every((column) => {
    const filter = filters[column.key] ?? {};
    const value = row[column.key];
    if (column.kind === "numeric") {
      const numeric = Number(value);
      if (filter.range) {
        if (filter.min && numeric < Number(filter.min)) return false;
        if (filter.max && numeric > Number(filter.max)) return false;
        return true;
      }
      if (filter.exact && String(value) !== filter.exact) return false;
      return true;
    }
    if (filter.dropdown) {
      if (filter.values?.length) return filter.values.includes(String(value));
      return true;
    }
    if (filter.exact && String(value) !== filter.exact) return false;
    return true;
  }));
}

function ParameterFilter({ column, value, onChange }: { column: FilterColumn; value: RunFilterValue; onChange: (value: RunFilterValue) => void }) {
  if (column.kind === "numeric") {
    return (
      <div className="parameter-filter-row">
        <label>{displayParamName(column.key)}</label>
        <div className="filter-control">
          {value.range ? (
            <div className="range-inputs">
              <input value={value.min ?? ""} onChange={(event) => onChange({ ...value, min: event.target.value })} placeholder="min" />
              <input value={value.max ?? ""} onChange={(event) => onChange({ ...value, max: event.target.value })} placeholder="max" />
            </div>
          ) : (
            <input value={value.exact ?? ""} onChange={(event) => onChange({ ...value, exact: event.target.value })} placeholder="exact match" />
          )}
          <label className="inline-filter"><input type="checkbox" checked={Boolean(value.range)} onChange={(event) => onChange({ ...value, range: event.target.checked })} /> Range</label>
        </div>
      </div>
    );
  }
  return (
    <div className="parameter-filter-row">
      <label>{displayParamName(column.key)}</label>
      <div className="filter-control">
        {value.dropdown ? (
          <select multiple value={value.values ?? []} onChange={(event) => onChange({ ...value, values: [...event.target.selectedOptions].map((option) => option.value) })}>
            {column.values.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        ) : (
          <input value={value.exact ?? ""} onChange={(event) => onChange({ ...value, exact: event.target.value })} placeholder="exact match" />
        )}
        <label className="inline-filter"><input type="checkbox" checked={Boolean(value.dropdown)} onChange={(event) => onChange({ ...value, dropdown: event.target.checked })} /> Dropdown</label>
      </div>
    </div>
  );
}

function displayParamName(key: string): string {
  return key.startsWith("params.") ? key.slice("params.".length) : key;
}
