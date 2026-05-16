export function ResultsPage() {
  return (
    <section className="page">
      <div className="page-title">
        <h2>Results</h2>
        <p>Project-specific result summaries are optional in SimMgr v1.</p>
      </div>
      <article className="card empty">
        <h3>No generic results source configured yet</h3>
        <p>
          Future projects can expose a configured TSV, CSV, or JSONL result summary here and link rows back to
          <code> run_id </code> and <code> attempt_id</code>.
        </p>
      </article>
    </section>
  );
}
