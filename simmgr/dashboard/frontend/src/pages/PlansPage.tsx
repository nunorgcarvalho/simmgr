import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import type { Navigate } from "../navigation";

const planFiles = ["plan_summary.txt", "sbatch_commands.sh", "selected_runs.tsv", "resource_predictions.tsv", "groups.tsv", "arrays.tsv", "submission.tsv"];

export function PlansPage({ initialPlanId: _initialPlanId, navigate }: { initialPlanId?: string; navigate?: Navigate }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const [file, setFile] = useState("plan_summary.txt");
  const plans = useQuery({ queryKey: ["plans"], queryFn: api.plans });
  const planId = String(selected?.plan_id ?? plans.data?.rows?.[0]?.plan_id ?? "");
  const preview = useQuery({ queryKey: ["planFile", planId, file], queryFn: () => api.planFile(planId, file), enabled: Boolean(planId && file) });
  return (
    <section className="page">
      <div className="page-title"><h2>Plans</h2><p>Review Slurm plans before submission and inspect plan artifacts.</p></div>
      <article className="card"><DataTable rows={plans.data?.rows ?? []} onSelect={setSelected} navigate={navigate} /></article>
      <article className="card">
        <div className="toolbar">
          <h3>{planId || "No plan selected"}</h3>
          <select value={file} onChange={(e) => setFile(e.target.value)}>{planFiles.map((name) => <option key={name}>{name}</option>)}</select>
        </div>
        <pre>{preview.data?.text ?? "Select a plan artifact."}</pre>
      </article>
    </section>
  );
}
