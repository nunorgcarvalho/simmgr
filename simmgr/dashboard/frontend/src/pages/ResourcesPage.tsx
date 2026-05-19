import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Scatter, ScatterChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import type { Navigate } from "../navigation";

export function ResourcesPage({ initialResourceModelId: _initialResourceModelId, navigate }: { initialResourceModelId?: string; navigate?: Navigate }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const [runtimeLog, setRuntimeLog] = useState(false);
  const [ramLog, setRamLog] = useState(false);
  const models = useQuery({ queryKey: ["resourceModels"], queryFn: api.resourceModels });
  const diagnostics = useQuery({ queryKey: ["resourceDiagnostics"], queryFn: api.resourceDiagnostics });
  const modelRows = useMemo(() => [...(models.data?.rows ?? [])].sort((a, b) => String(b.created_at ?? b.resource_model_id ?? "").localeCompare(String(a.created_at ?? a.resource_model_id ?? ""))), [models.data?.rows]);
  const diag = (diagnostics.data?.rows ?? []).map((row) => ({
    runtimePred: Number(row.predicted_time_minutes),
    runtimeObs: Number(row.observed_time_minutes),
    ramPred: Number(row.predicted_ram_gb),
    ramObs: Number(row.observed_max_rss_gb)
  }));
  return (
    <section className="page">
      <div className="page-title"><h2>Resources</h2><p>Resource models, diagnostics, and prediction quality.</p></div>
      <div className="grid two">
        <article className="card">
          <div className="section-header"><h3>Runtime prediction</h3><label><input type="checkbox" checked={runtimeLog} onChange={(event) => setRuntimeLog(event.target.checked)} /> log</label></div>
          <ResourceScatter data={diag} x="runtimePred" y="runtimeObs" log={runtimeLog} />
        </article>
        <article className="card">
          <div className="section-header"><h3>RAM prediction</h3><label><input type="checkbox" checked={ramLog} onChange={(event) => setRamLog(event.target.checked)} /> log</label></div>
          <ResourceScatter data={diag} x="ramPred" y="ramObs" log={ramLog} />
        </article>
      </div>
      <article className="card"><h3>Resource models</h3><DataTable rows={modelRows} onSelect={setSelected} navigate={navigate} columns={["resource_model_id", "created_at", "path", "training_attempt_count", "runtime_training_attempt_count", "memory_training_attempt_count", "fit_method"]} /></article>
      <article className="card">
        <h3>Diagnostics</h3>
        <p className="muted">Diagnostics are read from each plan's resource_assessment.tsv, so each row reflects the predictions used by that plan at planning time rather than a re-prediction from the currently selected model.</p>
        <DataTable rows={diagnostics.data?.rows ?? []} navigate={navigate} />
      </article>
    </section>
  );
}

function ResourceScatter({ data, x, y, log }: { data: Record<string, number>[]; x: string; y: string; log: boolean }) {
  const plotData = data
    .filter((row) => Number.isFinite(row[x]) && Number.isFinite(row[y]) && (!log || (row[x] > 0 && row[y] > 0)))
    .map((row) => log ? { ...row, [x]: Math.log10(row[x]), [y]: Math.log10(row[y]) } : row);
  return (
    <ResponsiveContainer width="100%" height={340}>
      <ScatterChart margin={{ top: 18, right: 22, bottom: 18, left: 4 }}>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis type="number" dataKey={x} name={log ? `log10 ${x}` : x} />
        <YAxis type="number" dataKey={y} name={log ? `log10 ${y}` : y} />
        <Tooltip cursor={{ strokeDasharray: "3 3" }} />
        <Scatter data={plotData} fill="#0f766e" />
      </ScatterChart>
    </ResponsiveContainer>
  );
}
