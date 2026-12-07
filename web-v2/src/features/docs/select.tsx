import type { ChangeEvent, ReactElement, ReactNode } from "react";

/** Token-styled native select. The chevron is drawn in CSS (no data: assets under the strict CSP). */
export function Select({ label, value, onChange, children }: { label: string; value: number; onChange: (value: number) => void; children: ReactNode }): ReactElement {
  return (
    <label className="docs-field">
      <span>{label}</span>
      <span className="docs-select">
        <select value={value} onChange={(event: ChangeEvent<HTMLSelectElement>) => onChange(Number(event.target.value))}>
          {children}
        </select>
      </span>
    </label>
  );
}
