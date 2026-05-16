import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

const colors = ["#2563eb", "#0f766e", "#d97706", "#dc2626", "#7c3aed", "#475569", "#be123c"];

export function StatusChart({ counts }: { counts: Record<string, number> }) {
  const data = Object.entries(counts ?? {}).map(([status, count]) => ({ status, count }));
  return (
    <ResponsiveContainer width="100%" height={320}>
      <BarChart data={data} margin={{ top: 28, right: 18, bottom: 56, left: 12 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#d7d0be" />
        <XAxis dataKey="status" angle={-30} textAnchor="end" interval={0} height={76} tick={{ fill: "#334155", fontSize: 12 }} />
        <YAxis allowDecimals={false} tick={{ fill: "#334155" }} />
        <Tooltip />
        <Bar dataKey="count" radius={[8, 8, 0, 0]} label={{ position: "top", fill: "#172026", fontSize: 12 }}>
          {data.map((_, i) => <Cell key={i} fill={colors[i % colors.length]} />)}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
