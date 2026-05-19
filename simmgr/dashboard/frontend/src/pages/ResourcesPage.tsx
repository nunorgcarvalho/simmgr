import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Scatter, ScatterChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import { JsonBlock } from "../components/JsonBlock";
import type { Navigate } from "../navigation";

export function ResourcesPage({ initialResourceModelId: _initialResourceModelId, navigate }: { initialResourceModelId?: string; navigate?: Navigate }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const models = useQuery({ queryKey: ["resourceModels"], queryFn: api.resourceModels });
  const diagnostics = useQuery({ queryKey: ["resourceDiagnostics"], queryFn: api.resourceDiagnostics });
  const modelId = String(selected?.resource_model_id ?? models.data?.rows?.[0]?.resource_model_id ?? "");
  const model = useQuery({ queryKey: ["resourceModel", modelId], queryFn: () => api.resourceModel(modelId), enabled: Boolean(modelId) });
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
        <article className="card"><h3>Runtime prediction</h3><ResourceScatter data={diag} x="runtimePred" y="runtimeObs" /></article>
        <article className="card"><h3>RAM prediction</h3><ResourceScatter data={diag} x="ramPred" y="ramObs" /></article>
      </div>
      <article className="card"><h3>Resource models</h3><DataTable rows={models.data?.rows ?? []} onSelect={setSelected} navigate={navigate} /></article>
      <article className="card"><h3>Model JSON</h3><JsonBlock value={model.data} fallback="Select a model." maxChars={8000} /></article>
      <article className="card"><h3>Diagnostics</h3><DataTable rows={diagnostics.data?.rows ?? []} navigate={navigate} /></article>
    </section>
  );
}

function ResourceScatter({ data, x, y }: { data: Record<string, number>[]; x: string; y: string }) {
  return (
    <ResponsiveContainer width="100%" height={340}>
      <ScatterChart margin={{ top: 18, right: 22, bottom: 18, left: 4 }}>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis type="number" dataKey={x} name={x} />
        <YAxis type="number" dataKey={y} name={y} />
        <Tooltip cursor={{ strokeDasharray: "3 3" }} />
        <Scatter data={data.filter((row) => Number.isFinite(row[x]) && Number.isFinite(row[y]))} fill="#0f766e" />
      </ScatterChart>
    </ResponsiveContainer>
  );
}
