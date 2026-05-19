import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState
} from "@tanstack/react-table";
import { useMemo, useState, type MouseEvent } from "react";
import type { Row } from "../api/types";
import type { Navigate } from "../navigation";
import { openProjectFile } from "../navigation";

interface Props {
  rows: Row[];
  columns?: string[];
  onSelect?: (row: Row) => void;
  onCellClick?: (row: Row, column: string) => boolean | void;
  navigate?: Navigate;
  maxRows?: number;
  compact?: boolean;
  wrapClassName?: string;
  disableAutoLinksFor?: string[];
}

export function DataTable({ rows, columns, onSelect, onCellClick, navigate, maxRows = 500, compact = false, wrapClassName = "", disableAutoLinksFor = [] }: Props) {
  const columnKey = columns?.join("\u0000") ?? "";
  const inferred = useMemo(() => columns ?? inferColumns(rows), [columnKey, rows]);
  const shown = useMemo(() => rows.slice(0, maxRows), [rows, maxRows]);
  const tableColumns = useMemo(
    () =>
      inferred.map((column): ColumnDef<Row> => ({
        id: column,
        accessorFn: (row) => row[column],
        header: column,
        cell: (info) => formatCell(info.getValue()),
        sortingFn: "alphanumeric"
      })),
    [inferred]
  );
  const [sorting, setSorting] = useState<SortingState>([]);
  const table = useReactTable({
    data: shown,
    columns: tableColumns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel()
  });
  return (
    <div>
      <div className="table-caption">
        Showing {shown.length.toLocaleString()} of {rows.length.toLocaleString()} rows. Text is selectable; click a row for details.
      </div>
      <div className={`table-wrap ${wrapClassName}`}>
        <table className={`data-table ${compact ? "compact" : ""}`}>
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => (
                  <th key={header.id}>
                    <button className="sort-header" onClick={header.column.getToggleSortingHandler()}>
                      <span className="header-text" title={String(header.column.columnDef.header ?? "")}>{flexRender(header.column.columnDef.header, header.getContext())}</span>
                      <span>{sortMarker(header.column.getIsSorted())}</span>
                    </button>
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => (
              <tr key={row.id} onClick={() => onSelect?.(row.original)}>
                {row.getVisibleCells().map((cell) => (
                  <td key={cell.id} onClick={(event) => handleCellClick(event, row.original, cell.column.id, onCellClick)}>
                    {renderCell(row.original, cell.column.id, cell.getValue(), navigate, disableAutoLinksFor)}
                  </td>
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

function sortMarker(direction: false | "asc" | "desc"): string {
  if (direction === "asc") return "↑";
  if (direction === "desc") return "↓";
  return "↕";
}

function handleCellClick(
  event: MouseEvent<HTMLTableCellElement>,
  row: Row,
  column: string,
  onCellClick?: (row: Row, column: string) => boolean | void,
) {
  const handled = onCellClick?.(row, column);
  if (handled) event.stopPropagation();
}

function renderCell(row: Row, column: string, value: unknown, navigate?: Navigate, disableAutoLinksFor: string[] = []) {
  const text = formatCell(value);
  if (!text) return "";
  if (disableAutoLinksFor.includes(column)) return text;
  if (column === "run_id" && navigate) return <button className="link-button" onClick={(event) => { event.stopPropagation(); navigate("runs", { runId: text }); }}>{text}</button>;
  if (column === "attempt_id" && navigate) return <button className="link-button" onClick={(event) => { event.stopPropagation(); navigate("attempts", { attemptId: text }); }}>{text}</button>;
  if ((column === "plan_id" || column === "plan" || column === "latest_plan_id") && navigate) return <button className="link-button" onClick={(event) => { event.stopPropagation(); navigate("plans", { planId: text }); }}>{text}</button>;
  if ((column === "resource_model_id" || column === "latest_resource_model_id") && navigate) return <button className="link-button" onClick={(event) => { event.stopPropagation(); navigate("resources", { resourceModelId: text }); }}>{text}</button>;
  if (isPathColumn(column, text)) {
    return <button className="link-button path-link" onClick={(event) => { event.stopPropagation(); openProjectFile(text); }}>{shortPath(text)}</button>;
  }
  return text;
}

function isPathColumn(column: string, value: string): boolean {
  return column.endsWith("_path") || column === "path" || value.includes("/logs/") || value.includes("/resource_models/");
}

function shortPath(path: string): string {
  const parts = path.split("/");
  if (parts.length <= 3) return path;
  return `.../${parts.slice(-3).join("/")}`;
}
