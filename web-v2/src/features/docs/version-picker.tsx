import { useId, useState, type FormEvent, type ReactElement } from "react";
import { clip, FIELD, VERSIONS_PAGE } from "./limits";
import type { DocsSource } from "./source";
import { useLoad } from "./use-load";

/**
 * A version picker that never lists the whole history: one page of 25 versions (newest first, with Newer and Older),
 * plus the pinned selection and the current and approved versions, plus a box to type any version number.
 */
export function VersionPicker({ source, docId, label, value, current, approved, onPick }: {
  source: DocsSource;
  docId: string;
  label: string;
  value: number;
  current: number;
  approved: number | null;
  onPick: (version: number) => void;
}): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [error, setError] = useState<string | null>(null);
  const id = useId();
  const page = useLoad(`versions:${docId}:${cursor ?? ""}`, () => source.versions(docId, { cursor, limit: VERSIONS_PAGE }));
  const items = page.state === "ready" ? page.data.items : [];
  const listed = new Map(items.map((version) => [version.version, version.author]));
  const numbers = new Set([...listed.keys(), value, current, ...(approved === null ? [] : [approved])]);
  const options = [...numbers].sort((a, b) => b - a).map((n) => {
    const author = listed.get(n);
    const marks = `${n === current ? " (current)" : ""}${n === approved ? " (approved)" : ""}`;
    return <option key={n} value={n}>{`v${n}${author !== undefined ? ` · ${clip(author, FIELD.author)}` : ""}${marks}`}</option>;
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const n = /^v?(\d{1,6})$/.exec(typed.trim());
    if (n === null || Number(n[1]) < 1 || Number(n[1]) > current) {
      setError(`Enter a version from 1 to ${current}.`);
      return;
    }
    setError(null);
    setTyped("");
    onPick(Number(n[1]));
  };
  return (
    <div className="docs-vpick" role="group" aria-label={label}>
      <label className="docs-field">
        <span>{label}</span>
        <span className="docs-select">
          <select value={value} onChange={(event) => onPick(Number(event.target.value))}>{options}</select>
        </span>
      </label>
      <button type="button" className="docs-btn" disabled={page.state !== "ready" || page.data.prev === null} onClick={() => page.state === "ready" && setCursor(page.data.prev)}>Newer</button>
      <button type="button" className="docs-btn" disabled={page.state !== "ready" || page.data.next === null} onClick={() => page.state === "ready" && setCursor(page.data.next)}>Older</button>
      <form className="docs-vgo" onSubmit={submit}>
        <input id={id} className="docs-input" inputMode="numeric" size={4} maxLength={7} placeholder="v#" aria-label={`${label}: go to version number`} value={typed} onChange={(event) => setTyped(event.target.value)} />
        <button type="submit" className="docs-btn">Go</button>
      </form>
      {error !== null ? <p className="docs-field-error" role="alert">{error}</p> : null}
    </div>
  );
}
