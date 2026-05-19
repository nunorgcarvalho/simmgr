import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";
import type { Navigate } from "../navigation";

const planFiles = ["selected_runs.tsv", "resource_predictions.tsv", "resource_assessment.tsv", "groups.tsv", "arrays.tsv", "submission.tsv", "plan_summary.txt", "sbatch_commands.sh"];
const tableNames: Record<string, string> = {
  "selected_runs.tsv": "selected_runs",
  "resource_predictions.tsv": "resource_predictions",
  "resource_assessment.tsv": "resource_assessment",
  "groups.tsv": "groups",
  "arrays.tsv": "arrays",
  "submission.tsv": "submission",
};

export function PlansPage({ initialPlanId: _initialPlanId, navigate }: { initialPlanId?: string; navigate?: Navigate }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const [file, setFile] = useState("selected_runs.tsv");
  const plans = useQuery({ queryKey: ["plans"], queryFn: api.plans });
  const planRows = useMemo(() => [...(plans.data?.rows ?? [])].sort((a, b) => String(b.created_at ?? b.plan_id ?? "").localeCompare(String(a.created_at ?? a.plan_id ?? ""))), [plans.data?.rows]);
  const planId = String(selected?.plan_id ?? _initialPlanId ?? planRows?.[0]?.plan_id ?? "");
  const preview = useQuery({ queryKey: ["planFile", planId, file], queryFn: () => api.planFile(planId, file), enabled: Boolean(planId && file) });
  const table = useQuery({ queryKey: ["planTable", planId, file], queryFn: () => api.planTable(planId, tableNames[file]), enabled: Boolean(planId && tableNames[file]) });
  return (
    <section className="page">
      <div className="page-title"><h2>Plans</h2><p>Review Slurm plans before submission and inspect plan artifacts.</p></div>
      <article className="card"><DataTable rows={planRows} onSelect={setSelected} navigate={navigate} /></article>
      <article className="card">
        <div className="toolbar">
          <h3>{planId || "No plan selected"}</h3>
          <select value={file} onChange={(e) => setFile(e.target.value)}>{planFiles.map((name) => <option key={name}>{name}</option>)}</select>
        </div>
        {tableNames[file] ? (
          <DataTable rows={table.data?.rows ?? []} navigate={navigate} maxRows={1000} />
        ) : (
          <pre>{preview.data?.text ?? "Select a plan artifact."}</pre>
        )}
      </article>
    </section>
  );
}
