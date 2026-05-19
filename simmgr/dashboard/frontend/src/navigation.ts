export type PageKey =
  | "overview"
  | "runs"
  | "attempts"
  | "manifests"
  | "plans"
  | "resources"
  | "logs"
  | "commands"
  | "results"
  | "docs";

export interface NavigationTarget {
  runId?: string;
  attemptId?: string;
  planId?: string;
  resourceModelId?: string;
  logPath?: string;
  docName?: string;
}

export type Navigate = (page: PageKey, target?: NavigationTarget) => void;

export function openProjectFile(path: string) {
  window.open(`/api/logs/open?path=${encodeURIComponent(path)}`, "_blank", "noopener,noreferrer");
}
