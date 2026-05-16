import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";

export function LogViewer({ logs }: { logs: Row[] }) {
  const [selected, setSelected] = useState<Row | null>(logs[0] ?? null);
  const [tail, setTail] = useState(true);
  const [pretty, setPretty] = useState(true);
  const mutation = useMutation({
    mutationFn: (path: string) => api.readLog({ path, tail, pretty_jsonl: pretty, max_lines: 400 })
  });
  const select = (log: Row) => {
    setSelected(log);
    mutation.mutate(String(log.path));
  };
  return (
    <div className="split">
      <div className="panel">
        <div className="toolbar">
          <label><input type="checkbox" checked={tail} onChange={(e) => setTail(e.target.checked)} /> tail</label>
          <label><input type="checkbox" checked={pretty} onChange={(e) => setPretty(e.target.checked)} /> pretty JSONL</label>
        </div>
        <div className="log-list">
          {logs.map((log) => (
            <button key={String(log.path)} className={selected?.path === log.path ? "selected" : ""} onClick={() => select(log)}>
              <b>{String(log.kind)}</b>
              <span>{String(log.name)}</span>
            </button>
          ))}
        </div>
      </div>
      <pre className="log-view">{mutation.data?.text ?? "Choose a log file to read it."}</pre>
    </div>
  );
}
