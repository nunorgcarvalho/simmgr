interface Props {
  label: string;
  value: string | number | undefined;
  tone?: "blue" | "green" | "amber" | "red";
  note?: string;
  onClick?: () => void;
}

export function StatCard({ label, value, tone = "blue", note, onClick }: Props) {
  const content = (
    <>
      <span>{label}</span>
      <strong>{value ?? "none"}</strong>
      {note ? <small>{note}</small> : null}
    </>
  );
  if (onClick) {
    return <button className={`stat-card ${tone} clickable-stat`} onClick={onClick}>{content}</button>;
  }
  return (
    <div className={`stat-card ${tone}`}>
      {content}
    </div>
  );
}
