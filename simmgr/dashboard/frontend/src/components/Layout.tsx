import { Activity, Archive, BarChart3, BookOpen, ChevronLeft, ChevronRight, FileText, FlaskConical, Home, ListChecks, PlayCircle, ScrollText, TerminalSquare } from "lucide-react";
import type { ReactNode } from "react";
import { useState } from "react";
import type { ProjectInfo } from "../api/types";
import type { Navigate, PageKey } from "../navigation";

const nav = [
  ["overview", "Overview", Home],
  ["runs", "Runs", ListChecks],
  ["attempts", "Attempts", Activity],
  ["manifests", "Manifests", Archive],
  ["plans", "Plans", FileText],
  ["resources", "Resources", BarChart3],
  ["logs", "Logs", ScrollText],
  ["commands", "Commands", TerminalSquare],
  ["results", "Results", FlaskConical],
  ["docs", "Docs", BookOpen]
] as const;

interface Props {
  page: PageKey;
  navigate: Navigate;
  project?: ProjectInfo;
  children: ReactNode;
}

export function Layout({ page, navigate, project, children }: Props) {
  const [collapsed, setCollapsed] = useState(false);
  return (
    <div className={`app-shell ${collapsed ? "sidebar-collapsed" : ""}`}>
      <aside className="sidebar">
        <div className="brand">
          <PlayCircle size={28} />
          <div>
            <strong>SimMgr</strong>
            <span>control room</span>
          </div>
        </div>
        <button className="collapse-button" onClick={() => setCollapsed((current) => !current)} title={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
          {collapsed ? <ChevronRight size={18} /> : <ChevronLeft size={18} />}
        </button>
        <nav>
          {nav.map(([key, label, Icon]) => (
            <button key={key} className={page === key ? "active" : ""} onClick={() => navigate(key)}>
              <Icon size={18} />
              <span>{label}</span>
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
