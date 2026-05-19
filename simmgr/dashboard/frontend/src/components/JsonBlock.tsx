import { useState } from "react";

export function JsonBlock({ value, fallback, maxChars = 12000 }: { value: unknown; fallback: string; maxChars?: number }) {
  const [expanded, setExpanded] = useState(false);
  if (value === undefined || value === null) return <pre>{fallback}</pre>;
  const text = safeJsonStringify(value);
  const truncated = text.length > maxChars && !expanded;
  return (
    <div>
      <pre>{truncated ? `${text.slice(0, maxChars)}\n... truncated ${text.length - maxChars} characters ...` : text}</pre>
      {text.length > maxChars && (
        <button className="secondary-button" onClick={() => setExpanded((current) => !current)}>
          {expanded ? "Collapse JSON" : "Show full JSON"}
        </button>
      )}
    </div>
  );
}

function safeJsonStringify(value: unknown): string {
  const seen = new WeakSet<object>();
  return JSON.stringify(
    value,
    (_key, item) => {
      if (typeof item === "bigint") return item.toString();
      if (typeof item === "object" && item !== null) {
        if (seen.has(item)) return "[Circular]";
        seen.add(item);
      }
      return item;
    },
    2
  );
}
