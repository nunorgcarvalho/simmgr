import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Layout } from "./components/Layout";
import type { NavigationTarget, PageKey } from "./navigation";
import { AttemptsPage } from "./pages/AttemptsPage";
import { CommandsPage } from "./pages/CommandsPage";
import { DocsPage } from "./pages/DocsPage";
import { LogsPage } from "./pages/LogsPage";
import { ManifestsPage } from "./pages/ManifestsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlansPage } from "./pages/PlansPage";
import { ResourcesPage } from "./pages/ResourcesPage";
import { ResultsPage } from "./pages/ResultsPage";
import { RunsPage } from "./pages/RunsPage";

export function App() {
  const [page, setPage] = useState<PageKey>("overview");
  const [target, setTarget] = useState<NavigationTarget>({});
  const project = useQuery({ queryKey: ["project"], queryFn: api.project });
  const navigate = (nextPage: PageKey, nextTarget: NavigationTarget = {}) => {
    setTarget(nextTarget);
    setPage(nextPage);
  };
  return (
    <Layout page={page} navigate={navigate} project={project.data}>
      <ErrorBoundary key={`${page}:${JSON.stringify(target)}`}>
        {page === "overview" && <OverviewPage navigate={navigate} />}
        {page === "runs" && <RunsPage initialRunId={target.runId} navigate={navigate} />}
        {page === "attempts" && <AttemptsPage initialAttemptId={target.attemptId} initialRunId={target.runId} navigate={navigate} />}
        {page === "manifests" && <ManifestsPage />}
        {page === "plans" && <PlansPage initialPlanId={target.planId} navigate={navigate} />}
        {page === "resources" && <ResourcesPage initialResourceModelId={target.resourceModelId} navigate={navigate} />}
        {page === "logs" && <LogsPage initialLogPath={target.logPath} navigate={navigate} />}
        {page === "commands" && <CommandsPage />}
        {page === "results" && <ResultsPage />}
        {page === "docs" && <DocsPage initialDocName={target.docName} />}
      </ErrorBoundary>
    </Layout>
  );
}
