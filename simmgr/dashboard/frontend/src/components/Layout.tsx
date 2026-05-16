import { Activity, Archive, BarChart3, FileText, FlaskConical, Home, ListChecks, PlayCircle, ScrollText, TerminalSquare } from "lucide-react";
import type { ReactNode } from "react";
import type { ProjectInfo } from "../api/types";

const nav = [
  ["overview", "Overview", Home],
  ["runs", "Runs", ListChecks],
  ["attempts", "Attempts", Activity],
  ["manifests", "Manifests", Archive],
  ["plans", "Plans", FileText],
  ["resources", "Resources", BarChart3],
  ["logs", "Logs", ScrollText],
  ["commands", "Commands", TerminalSquare],
  ["results", "Results", FlaskConical]
] as const;

interface Props {
  page: string;
  setPage: (page: string) => void;
  project?: ProjectInfo;
  children: ReactNode;
}

export function Layout({ page, setPage, project, children }: Props) {
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <PlayCircle size={28} />
          <div>
            <strong>SimMgr</strong>
            <span>control room</span>
          </div>
        </div>
        <nav>
          {nav.map(([key, label, Icon]) => (
            <button key={key} className={page === key ? "active" : ""} onClick={() => setPage(key)}>
              <Icon size={18} />
              {label}
            </button>
          ))}
        </nav>
      </aside>
      <main className="main">
        <header className="topbar">
          <div>
            <p className="eyebrow">Local dashboard</p>
            <h1>{project?.project_name ?? "SimMgr project"}</h1>
          </div>
          <div className="project-pill" title={project?.project_config_path}>
            {project?.project_root ?? "Loading project..."}
          </div>
        </header>
        {children}
      </main>
    </div>
  );
}
