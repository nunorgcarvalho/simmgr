import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Layout } from "./components/Layout";
import { AttemptsPage } from "./pages/AttemptsPage";
import { CommandsPage } from "./pages/CommandsPage";
import { LogsPage } from "./pages/LogsPage";
import { ManifestsPage } from "./pages/ManifestsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlansPage } from "./pages/PlansPage";
import { ResourcesPage } from "./pages/ResourcesPage";
import { ResultsPage } from "./pages/ResultsPage";
import { RunsPage } from "./pages/RunsPage";

export function App() {
  const [page, setPage] = useState("overview");
  const project = useQuery({ queryKey: ["project"], queryFn: api.project });
  return (
    <Layout page={page} setPage={setPage} project={project.data}>
      <ErrorBoundary key={page}>
        {page === "overview" && <OverviewPage />}
        {page === "runs" && <RunsPage />}
        {page === "attempts" && <AttemptsPage />}
        {page === "manifests" && <ManifestsPage />}
        {page === "plans" && <PlansPage />}
        {page === "resources" && <ResourcesPage />}
        {page === "logs" && <LogsPage />}
        {page === "commands" && <CommandsPage />}
        {page === "results" && <ResultsPage />}
      </ErrorBoundary>
    </Layout>
  );
}
