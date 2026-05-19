export function JsonBlock({ value, fallback }: { value: unknown; fallback: string }) {
  if (value === undefined || value === null) return <pre>{fallback}</pre>;
  return <pre>{safeJsonStringify(value)}</pre>;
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
