import type { Row } from "../api/types";

interface Props {
  title: string;
  row?: Row | null;
  columns?: string[];
  labelForKey?: (key: string) => string;
}

export function DetailCard({ title, row, columns, labelForKey = (key) => key }: Props) {
  const entries = row ? visibleEntries(row, columns) : [];
  return (
    <div className="detail-card">
      <h4>{title}</h4>
      {entries.length === 0 ? (
        <p className="muted">No detail loaded.</p>
      ) : (
        <dl>
          {entries.map(([key, value]) => (
            <div key={key}>
              <dt>{labelForKey(key)}</dt>
              <dd title={formatValue(value)}>{formatValue(value)}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function visibleEntries(row: Row, columns?: string[]): [string, unknown][] {
  const keys = columns ?? Object.keys(row);
  return keys.filter((key) => key in row).map((key) => [key, row[key]]);
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "-";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
