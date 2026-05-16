interface Props {
  label: string;
  value: string | number | undefined;
  tone?: "blue" | "green" | "amber" | "red";
  note?: string;
}

export function StatCard({ label, value, tone = "blue", note }: Props) {
  return (
    <div className={`stat-card ${tone}`}>
      <span>{label}</span>
      <strong>{value ?? "none"}</strong>
      {note ? <small>{note}</small> : null}
    </div>
  );
}
