import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Row } from "../api/types";
import { DataTable } from "../components/DataTable";

export function ManifestsPage() {
  const [selected, setSelected] = useState<Row | null>(null);
  const manifests = useQuery({ queryKey: ["manifests"], queryFn: api.manifests });
  const manifestId = String(selected?.manifest_id ?? manifests.data?.rows?.[0]?.manifest_id ?? "");
  const rows = useQuery({ queryKey: ["manifestRows", manifestId], queryFn: () => api.manifestRows(manifestId), enabled: Boolean(manifestId) });
  return (
    <section className="page">
      <div className="page-title"><h2>Manifests</h2><p>Immutable simulation manifests and preview rows.</p></div>
      <article className="card"><DataTable rows={manifests.data?.rows ?? []} onSelect={setSelected} /></article>
      <article className="card"><h3>Preview {manifestId}</h3><DataTable rows={rows.data?.rows ?? []} maxRows={500} /></article>
    </section>
  );
}
