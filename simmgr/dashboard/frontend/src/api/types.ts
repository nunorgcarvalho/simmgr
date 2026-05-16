export type Row = Record<string, unknown>;

export interface TableResponse<T extends Row = Row> {
  rows: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProjectInfo {
  project_name: string;
  project_root: string;
  project_config_path: string;
  registry_path: string;
  slurm: Row;
  resources: Row;
  paths: Row;
}

export interface Overview {
  project_name: string;
  project_root: string;
  project_config: string;
  latest_manifest_id: string;
  latest_plan_id: string;
  latest_resource_model_id: string;
  total_runs: number;
  total_attempts: number;
  pending_runs: number;
  active_runs: number;
  succeeded_runs: number;
  failed_oom_runs: number;
  failed_timeout_runs: number;
  failed_simulator_error_runs: number;
  failed_unknown_runs: number;
  registry_updated_at: string;
  run_status_counts: Record<string, number>;
  attempt_status_counts: Record<string, number>;
  recent_failed_attempts: Row[];
  recent_commands: Row[];
}

export interface CommandRecord extends Row {
  command_id: string;
  command_type: string;
  status: string;
  project_config_path: string;
  arguments: Row;
  started_at: string;
  ended_at?: string;
  stdout: string;
  stderr: string;
  result: unknown;
  error_message: string;
}
