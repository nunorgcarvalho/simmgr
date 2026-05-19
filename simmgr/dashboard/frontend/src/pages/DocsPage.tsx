import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { marked } from "marked";
import { api } from "../api/client";
import type { Row } from "../api/types";

export function DocsPage({ initialDocName }: { initialDocName?: string }) {
  const [selected, setSelected] = useState(initialDocName ?? "user_manual.md");
  const docs = useQuery({ queryKey: ["docs"], queryFn: api.docs });
  const docName = selected || String(docs.data?.rows?.[0]?.name ?? "user_manual.md");
  const doc = useQuery({ queryKey: ["doc", docName], queryFn: () => api.doc(docName), enabled: Boolean(docName) });
  const html = useMemo(() => marked.parse(doc.data?.markdown ?? ""), [doc.data?.markdown]);
  return (
    <section className="page">
      <div className="page-title"><h2>Docs</h2><p>Markdown documentation from the SimMgr docs directory.</p></div>
      <div className="docs-layout">
        <aside className="card docs-sidebar">
          <h3>Markdown files</h3>
          <div className="log-list">
            {[...(docs.data?.rows ?? [])].sort((a, b) => String(a.name) === "user_manual.md" ? -1 : String(b.name) === "user_manual.md" ? 1 : String(a.name).localeCompare(String(b.name))).map((row: Row) => (
              <button key={String(row.name)} className={docName === row.name ? "selected" : ""} onClick={() => setSelected(String(row.name))}>
                <b>{String(row.name)}</b>
                <span>{Number(row.size_bytes ?? 0).toLocaleString()} bytes</span>
              </button>
            ))}
          </div>
        </aside>
        <article className="card doc-view">
          <h3>{docName || "Select a doc"}</h3>
          {doc.isError ? <pre>{String(doc.error)}</pre> : <div className="markdown-body" dangerouslySetInnerHTML={{ __html: String(html) }} />}
        </article>
      </div>
    </section>
  );
}
