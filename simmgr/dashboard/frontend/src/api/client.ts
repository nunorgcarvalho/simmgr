import type { CommandRecord, Overview, ProjectInfo, Row, TableResponse } from "./types";

const API_BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${text}`);
  }
  return response.json() as Promise<T>;
}

function query(params: Record<string, string | number | boolean | undefined | null>): string {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") qs.set(key, String(value));
  });
  const text = qs.toString();
  return text ? `?${text}` : "";
}

export const api = {
  project: () => request<ProjectInfo>("/project"),
  overview: () => request<Overview>("/overview"),
  runs: (params: Record<string, string | number | boolean | undefined | null>) => request<TableResponse>(`/runs${query(params)}`),
  run: (runId: string) => request<{ run: Row; attempts: Row[] }>(`/runs/${encodeURIComponent(runId)}`),
  attempts: (params: Record<string, string | number | boolean | undefined | null>) => request<TableResponse>(`/attempts${query(params)}`),
  attempt: (attemptId: string) => request<Row>(`/attempts/${encodeURIComponent(attemptId)}`),
  manifests: () => request<{ rows: Row[] }>("/manifests"),
  manifestRows: (manifestId: string) => request<{ rows: Row[] }>(`/manifests/${encodeURIComponent(manifestId)}/rows`),
  plans: () => request<{ rows: Row[] }>("/plans"),
  planFile: (planId: string, fileName: string) => request<{ text: string }>(`/plans/${encodeURIComponent(planId)}/file/${encodeURIComponent(fileName)}`),
  planTable: (planId: string, tableName: string) => request<{ rows: Row[] }>(`/plans/${encodeURIComponent(planId)}/table/${encodeURIComponent(tableName)}`),
  resourceModels: () => request<{ rows: Row[] }>("/resources/models"),
  resourceModel: (modelId: string) => request<Row>(`/resources/models/${encodeURIComponent(modelId)}`),
  resourceDiagnostics: () => request<{ rows: Row[] }>("/resources/diagnostics"),
  logs: (search = "") => request<{ rows: Row[] }>(`/logs${query({ search })}`),
  readLog: (body: Row) => request<{ path: string; text: string }>("/logs/read", { method: "POST", body: JSON.stringify(body) }),
  docs: () => request<{ rows: Row[] }>("/project-docs"),
  doc: (name: string) => request<{ name: string; markdown: string }>(`/project-docs/${encodeURIComponent(name)}`),
  commands: () => request<{ rows: CommandRecord[] }>("/commands"),
  command: (name: string, body: Row = {}) => request<CommandRecord>(`/commands/${name}`, { method: "POST", body: JSON.stringify(body) })
};
