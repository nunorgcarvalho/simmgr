import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { LogViewer } from "../components/LogViewer";
import type { Navigate } from "../navigation";

export function LogsPage({ initialLogPath: _initialLogPath, navigate: _navigate }: { initialLogPath?: string; navigate?: Navigate }) {
  const [search, setSearch] = useState("");
  const logs = useQuery({ queryKey: ["logs", search], queryFn: () => api.logs(search) });
  return (
    <section className="page">
      <div className="page-title"><h2>Logs</h2><p>Search attempt, group, Slurm, and dashboard command logs.</p></div>
      <div className="toolbar"><input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search log filenames..." /></div>
      <LogViewer logs={logs.data?.rows ?? []} />
    </section>
  );
}
