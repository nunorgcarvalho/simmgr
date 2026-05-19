import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState
} from "@tanstack/react-table";
import { useMemo, useState } from "react";
import type { Row } from "../api/types";

interface Props {
  rows: Row[];
  columns?: string[];
  onSelect?: (row: Row) => void;
  maxRows?: number;
}

export function DataTable({ rows, columns, onSelect, maxRows = 500 }: Props) {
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
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => (
                  <th key={header.id}>
                    <button className="sort-header" onClick={header.column.getToggleSortingHandler()}>
                      {flexRender(header.column.columnDef.header, header.getContext())}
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
                  <td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>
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
  if (direction === "asc") return " up";
  if (direction === "desc") return " down";
  return "";
}
