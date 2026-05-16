import type { Row } from "../api/types";

interface Props {
  rows: Row[];
  columns?: string[];
  onSelect?: (row: Row) => void;
  maxRows?: number;
}

export function DataTable({ rows, columns, onSelect, maxRows = 500 }: Props) {
  const inferred = columns ?? inferColumns(rows);
  const shown = rows.slice(0, maxRows);
  return (
    <div>
      <div className="table-caption">
        Showing {shown.length.toLocaleString()} of {rows.length.toLocaleString()} rows. Text is selectable; click a row for details.
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>{inferred.map((column) => <th key={column}>{column}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map((row, idx) => (
              <tr key={String(row.run_id ?? row.attempt_id ?? idx)} onClick={() => onSelect?.(row)}>
                {inferred.map((column) => (
                  <td key={column}>{formatCell(row[column])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function inferColumns(rows: Row[]): string[] {
  const preferred = [
    "run_id",
    "attempt_id",
    "param_set_id",
    "replicate",
    "attempt",
    "status",
    "plan_id",
    "group_id",
    "array_id",
    "slurm_job_id",
    "allocated_time_minutes",
    "allocated_ram_gb",
    "elapsed_seconds",
    "max_rss_gb",
    "exit_reason",
    "params.N",
    "params.num_variants",
    "params.h2"
  ];
  const all = new Set(rows.flatMap((row) => Object.keys(row)));
  return [...preferred.filter((key) => all.has(key)), ...[...all].filter((key) => !preferred.includes(key)).slice(0, 12)];
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
