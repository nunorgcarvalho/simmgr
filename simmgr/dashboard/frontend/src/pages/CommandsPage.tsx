import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { DataTable } from "../components/DataTable";

export function CommandsPage() {
  const queryClient = useQueryClient();
  const [planStatus, setPlanStatus] = useState("pending");
  const [where, setWhere] = useState("");
  const [pilot, setPilot] = useState("");
  const [retryPolicy, setRetryPolicy] = useState("");
  const [generous, setGenerous] = useState(false);
  const [oneRunPerGroup, setOneRunPerGroup] = useState(false);
  const [submitPlan, setSubmitPlan] = useState("latest");
  const [confirm, setConfirm] = useState(false);
  const history = useQuery({ queryKey: ["commands"], queryFn: api.commands });
  const mutation = useMutation({
    mutationFn: ({ name, body }: { name: string; body?: Record<string, unknown> }) => api.command(name, body ?? {}),
    onSuccess: () => {
      queryClient.invalidateQueries();
    }
  });
  return (
    <section className="page">
      <div className="page-title"><h2>Commands</h2><p>Run known SimMgr operations through safe, logged API actions.</p></div>
      <div className="grid two">
        <article className="card">
          <h3>Command help</h3>
          <p><b>Dry-run submission</b> prints or records what would be submitted to Slurm without actually calling `sbatch`.</p>
          <p><b>Retry policy: oom</b> replans failed OOM runs with increased RAM. <b>timeout</b> replans timed-out runs with increased time.</p>
          <p><b>Generous resources</b> uses conservative defaults or caps rather than relying tightly on the learned resource model, which is useful for pilots and recovery runs.</p>
          <p className="muted">Dashboard command history is shown below. Raw dashboard command logs are intentionally kept on this page rather than mixed into the Logs browser.</p>
        </article>
        <article className="card command-card">
          <h3>Safe maintenance</h3>
          <button onClick={() => mutation.mutate({ name: "build-manifest" })}>Build Manifest</button>
          <button onClick={() => mutation.mutate({ name: "ingest-manifest", body: { manifest: "latest" } })}>Ingest Latest Manifest</button>
          <button onClick={() => mutation.mutate({ name: "collect-status", body: {} })}>Collect Status</button>
          <button onClick={() => mutation.mutate({ name: "learn-resources" })}>Learn Resources</button>
          <button onClick={() => mutation.mutate({ name: "export-registry" })}>Export Registry</button>
        </article>
        <article className="card command-card">
          <h3>Plan jobs</h3>
          <label>Status<input value={planStatus} onChange={(e) => setPlanStatus(e.target.value)} /></label>
          <label>Where<input value={where} onChange={(e) => setWhere(e.target.value)} placeholder="params.N >= 2000" /></label>
          <label>Pilot set<input value={pilot} onChange={(e) => setPilot(e.target.value)} placeholder="pilot_001.tsv" /></label>
          <label>Retry policy<select value={retryPolicy} onChange={(e) => setRetryPolicy(e.target.value)}>
            <option value="">none</option>
            <option value="oom">oom</option>
            <option value="timeout">timeout</option>
          </select></label>
          <label className="inline"><input type="checkbox" checked={generous} onChange={(e) => setGenerous(e.target.checked)} /> generous resources</label>
          <label className="inline"><input type="checkbox" checked={oneRunPerGroup} onChange={(e) => setOneRunPerGroup(e.target.checked)} /> one run per group</label>
          <button onClick={() => mutation.mutate({ name: "plan-jobs", body: {
            status: planStatus || null,
            where: where || null,
            pilot_set: pilot || null,
            retry_policy: retryPolicy || null,
            generous_resources: generous,
            one_run_per_group: oneRunPerGroup
          } })}>Create Plan</button>
        </article>
        <article className="card command-card danger">
          <h3>Submit plan</h3>
          <label>Plan<input value={submitPlan} onChange={(e) => setSubmitPlan(e.target.value)} /></label>
          <label className="inline"><input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> I confirm real Slurm submission</label>
          <button onClick={() => mutation.mutate({ name: "submit-jobs", body: { plan: submitPlan, dry_run: !confirm, confirm } })}>
            {confirm ? "Submit to Slurm" : "Dry-run submission"}
          </button>
        </article>
        <article className="card"><h3>Last command</h3><pre>{mutation.data ? JSON.stringify(mutation.data, null, 2) : mutation.error ? String(mutation.error) : "No command run yet."}</pre></article>
      </div>
      <article className="card"><h3>Command history</h3><DataTable rows={history.data?.rows ?? []} /></article>
    </section>
  );
}
