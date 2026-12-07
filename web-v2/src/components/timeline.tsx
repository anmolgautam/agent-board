import type { ReactElement } from "react";

export function Timeline({ items }: { items: { id: string; label: string; text: string }[] }): ReactElement {
  return (
    <ol className="space-y-2 border-l border-[var(--hair-2)] pl-3">
      {items.map((item) => (
        <li key={item.id}>
          <p className="font-semibold">{item.label}</p>
          <p className="text-[var(--t2)]">{item.text}</p>
        </li>
      ))}
    </ol>
  );
}
