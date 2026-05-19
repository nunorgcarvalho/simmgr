import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { DataTable } from "../components/DataTable";
import { StatCard } from "../components/StatCard";
import { StatusChart } from "../components/StatusChart";
import type { Navigate } from "../navigation";

export function OverviewPage({ navigate }: { navigate?: Navigate }) {
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview });
  const data = overview.data;
  return (
    <section className="page">
      <div className="hero-card">
        <p className="eyebrow">Project overview</p>
        <h2>{data?.project_name ?? "Loading..."}</h2>
        <p>{data?.project_root}</p>
        <code>{data?.project_config}</code>
      </div>
      <div className="stat-grid">
        <StatCard label="Runs" value={data?.total_runs} note="logical runs" />
        <StatCard label="Attempts" value={data?.total_attempts} note="execution records" />
        <StatCard label="Succeeded" value={data?.succeeded_runs} tone="green" />
        <StatCard label="Active" value={data?.active_runs} tone="amber" />
        <StatCard label="OOM" value={data?.failed_oom_runs} tone="red" />
        <StatCard label="Simulator errors" value={data?.failed_simulator_error_runs} tone="red" />
        <StatCard label="Latest plan" value={data?.latest_plan_id || "none"} onClick={data?.latest_plan_id ? () => navigate?.("plans", { planId: data.latest_plan_id }) : undefined} />
        <StatCard label="Latest model" value={data?.latest_resource_model_id || "none"} onClick={data?.latest_resource_model_id ? () => navigate?.("resources", { resourceModelId: data.latest_resource_model_id }) : undefined} />
      </div>
      <div className="grid two">
        <article className="card"><h3>Run status</h3><StatusChart counts={data?.run_status_counts ?? {}} /></article>
        <article className="card"><h3>Attempt status</h3><StatusChart counts={data?.attempt_status_counts ?? {}} /></article>
      </div>
      <div className="grid two">
        <article className="card"><h3>Recent failed attempts</h3><DataTable rows={data?.recent_failed_attempts ?? []} columns={["attempt_id", "status", "plan_id", "group_id", "array_id", "slurm_job_id", "exit_reason"]} navigate={navigate} /></article>
        <article className="card"><h3>Recent dashboard commands</h3><DataTable rows={data?.recent_commands ?? []} navigate={navigate} /></article>
      </div>
    </section>
  );
}
