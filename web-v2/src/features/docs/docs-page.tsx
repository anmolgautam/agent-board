import { AgentName } from "../../components/ui/agent-name";
import { useCallback, useEffect, useMemo, useReducer, useState, type ReactElement } from "react";
import { navigateView, useRoute } from "../../app/router";
import { CommentMarker, ReadView, titleHeadingAnchor } from "./body";
import { CommentsPanel } from "./comments";
import { DiffControls, DiffView } from "./diff-view";
import { DocList, STATUS_LABEL } from "./doc-list";
import "./docs.css";
import { createFixtureSource } from "./fixture";
import { bannerText, defaultDiff, formatTime } from "./format";
import { clip, FIELD } from "./limits";
import { DocLink, NavProvider, useNavigate } from "./nav";
import { OutlineSlot } from "./outline";
import { RawView } from "./raw-view";
import { docsHref, parseDocsLocation, type DocsLocation } from "./route";
import type { DocsSource } from "./source";
import type { BlockComments, DocSummary } from "./types";
import { useLoad } from "./use-load";
import { VersionPicker } from "./version-picker";

const defaultSource = createFixtureSource();

/** Route glue for `/docs` and `/docs/:id` (`?v=N`, `?diff=A..B`, `?raw=A-B`, `#anchor`). The shell mounts this. */
export function DocsTab({ source = defaultSource }: { source?: DocsSource }): ReactElement {
  const { view, docId, viewQuery, hash } = useRoute();
  const [navigationCount, refreshLocation] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    window.addEventListener("hashchange", refreshLocation);
    window.addEventListener("popstate", refreshLocation);
    return () => {
      window.removeEventListener("hashchange", refreshLocation);
      window.removeEventListener("popstate", refreshLocation);
    };
  }, []);
  const navigate = useCallback((href: string) => {
    if (href.startsWith("#")) {
      navigateView({ hash: href });
    } else {
      const target = new URL(href, "http://docs.invalid");
      navigateView({ path: target.pathname, search: target.search, hash: target.hash });
    }
    refreshLocation();
  }, []);
  // A fresh location lets the pager focus the target again even when the URL is identical.
  const location = useMemo(() => {
    if (view !== "docs") return null;
    return parseDocsLocation(docId === null ? "/docs" : `/docs/${docId}`, viewQuery === null ? "" : `?${viewQuery}`, hash);
  }, [view, docId, viewQuery, hash, navigationCount]);
  if (location === null) return <p className="docs-note" role="alert">No doc selected.</p>;
  return (
    <NavProvider value={navigate}>
      <div className="docs-view" data-open={location.docId !== null ? "true" : "false"}>
        <DocList source={source} selected={location.docId} />
        {location.docId === null ? (
          <main className="docs-main docs-empty" aria-label="Document"><p className="docs-note">Select a doc to read it.</p></main>
        ) : (
          <DocPane key={location.docId} source={source} docId={location.docId} location={location} />
        )}
      </div>
    </NavProvider>
  );
}

function DocPane({ source, docId, location }: { source: DocsSource; docId: string; location: DocsLocation }): ReactElement {
  const doc = useLoad(`doc:${docId}`, () => source.doc(docId));
  if (doc.state === "loading") return <main className="docs-main" aria-label="Document"><p className="docs-note">Loading…</p></main>;
  if (doc.state === "error" || doc.data === null) return <main className="docs-main" aria-label="Document"><p className="docs-note" role="alert">Doc not found.</p></main>;
  return <DocLoaded source={source} summary={doc.data} location={location} />;
}

function DocLoaded({ source, summary, location }: { source: DocsSource; summary: DocSummary; location: DocsLocation }): ReactElement {
  const viewing = location.version ?? summary.current_version;
  const body = useLoad(`body:${summary.id}:${viewing}`, () => source.body(summary.id, viewing));
  const meta = useLoad(`version:${summary.id}:${viewing}`, () => source.version(summary.id, viewing));
  const counts = useLoad(`counts:${summary.id}:${viewing}`, () => source.blockComments(summary.id, viewing));
  const [activeAnchor, setActiveAnchor] = useState<string | null>(location.anchor);
  const [selected, setSelected] = useState<{ anchor: string; key: number; version: number } | null>(null);
  const [outlineSlot, setOutlineSlot] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (location.anchor !== null) setActiveAnchor(location.anchor);
  }, [location]);
  const blocks = body.state === "ready" ? body.data : null;
  const countMap = useMemo(() => new Map<string, BlockComments>((counts.state === "ready" ? counts.data : []).map((count) => [count.anchor, count])), [counts]);
  const anchors = useMemo(() => new Set(blocks?.blocks.map((block) => block.anchor)), [blocks]);
  const onMarker = (anchor: string) => {
    setActiveAnchor(anchor);
    setSelected((current) => ({ anchor, key: (current?.key ?? 0) + 1, version: viewing }));
  };
  const titleAnchor = titleHeadingAnchor(blocks, summary.title);
  const version = meta.state === "ready" ? meta.data : null;
  const diffMode = location.diff !== null;
  const readVersion = !diffMode && location.raw === null ? viewing : null;
  const titleCount = readVersion !== null && titleAnchor !== undefined ? countMap.get(titleAnchor) : undefined;
  const previous = defaultDiff(summary, "previous");
  let view: ReactElement;
  if (location.diff !== null) view = <ChangesPane source={source} summary={summary} from={location.diff.from} to={location.diff.to} location={location} />;
  else if (location.raw !== null) view = <RawView source={source} docId={summary.id} version={viewing} current={summary.current_version} range={location.raw} back={location.anchor} />;
  else if (blocks === null) view = <p className="docs-note" role={body.state === "loading" ? undefined : "alert"}>{body.state === "loading" ? "Loading…" : "That version does not exist."}</p>;
  else view = <ReadView docId={summary.id} body={blocks} title={summary.title} counts={countMap} activeAnchor={activeAnchor} target={{ anchor: location.anchor, key: location }} onMarker={onMarker} />;

  return (
    <OutlineSlot.Provider value={outlineSlot}>
      <main className="docs-main" aria-label="Document">
        <header className="docs-head">
          <div className="docs-title-row">
            <DocLink href="/docs" className="docs-back">Docs</DocLink>
            <span className="docs-id">{summary.id}</span>
            <h2 className="docs-title" id={titleAnchor}>{clip(summary.title, FIELD.title)}</h2>
            {titleCount !== undefined && titleCount.total > 0 ? <CommentMarker count={titleCount} onClick={() => onMarker(titleCount.anchor)} /> : null}
          </div>
          <p className="docs-status-line" aria-label="Review status">
            <span className="docs-pill"><span className="docs-dot" data-status={summary.status} aria-hidden="true" />{STATUS_LABEL[summary.status]}</span>
            <span>{bannerText(summary)}</span>
            {viewing !== summary.current_version ? <span className="docs-viewing">Viewing v{viewing} of {summary.current_version}</span> : null}
          </p>
          <div className="docs-controls">
            {diffMode ? null : <ReadPicker source={source} summary={summary} viewing={viewing} />}
            <nav className="docs-tabs" aria-label="Doc view">
              <DocLink href={docsHref(summary.id, viewing === summary.current_version ? {} : { version: viewing })} current={!diffMode} className="docs-tab">Read</DocLink>
              {previous === null ? <span className="docs-tab" aria-disabled="true">Source</span> : <DocLink href={docsHref(summary.id, { diff: previous })} current={diffMode} className="docs-tab">Source</DocLink>}
            </nav>
          </div>
          {version !== null && !diffMode ? (
            <p className="docs-meta">
              v{version.version} by <AgentName name={clip(version.author, FIELD.author)} /> · {formatTime(version.created_at)} · {clip(version.reason, FIELD.reason)}
              {version.cause !== null ? <> · after <span className="docs-id">{clip(version.cause, FIELD.author)}</span></> : null}
              {version.source === "repo" ? <> · repo <span className="docs-id">{clip(`${version.repo}:${version.path}`, FIELD.reason)}@{(version.commit_sha ?? "").slice(0, 7)}</span></> : null}
              {version.source === "restore" ? " · restored" : null}
            </p>
          ) : null}
        </header>
        {view}
      </main>
      <aside className="docs-side" aria-label="Outline and comments">
        {/* Each view mounts the outline of its mounted page here (outline.tsx). */}
        <div className="docs-outline-slot" ref={setOutlineSlot} />
        <CommentsPanel key={readVersion ?? "source"} source={source} summary={summary} anchors={anchors}
          activeAnchor={activeAnchor} readVersion={readVersion}
          selected={selected !== null && selected.version === readVersion ? selected : null} onClear={() => setSelected(null)} />
      </aside>
    </OutlineSlot.Provider>
  );
}

function ReadPicker({ source, summary, viewing }: { source: DocsSource; summary: DocSummary; viewing: number }): ReactElement {
  const navigate = useNavigate();
  return (
    <VersionPicker source={source} docId={summary.id} label="Version" value={viewing} current={summary.current_version} approved={summary.approved_version}
      onPick={(version) => navigate(docsHref(summary.id, version === summary.current_version ? {} : { version }))} />
  );
}

function ChangesPane({ source, summary, from, to, location }: { source: DocsSource; summary: DocSummary; from: number; to: number; location: DocsLocation }): ReactElement {
  const heading = location.anchor !== null && location.anchor.startsWith("doc-heading-") ? location.anchor : null;
  return (
    <section className="docs-changes" aria-label="Changes">
      <h3 className="docs-h">Changes v{from} → v{to}</h3>
      <DiffControls source={source} doc={summary} from={from} to={to} />
      {heading !== null ? <HeadingLink source={source} summary={summary} from={from} to={to} anchor={heading} /> : null}
      <SourceChanges source={source} id={summary.id} from={from} to={to} location={location} />
    </section>
  );
}

/** A heading hash in Changes opens that heading in Read: the `to` version, or `from` when only `from` has it. */
function HeadingLink({ source, summary, from, to, anchor }: { source: DocsSource; summary: DocSummary; from: number; to: number; anchor: string }): ReactElement {
  const pair = useLoad(`bodies:${summary.id}:${from}:${to}`, () => Promise.all([source.body(summary.id, from), source.body(summary.id, to)]));
  if (pair.state === "loading") return <p className="docs-note">Looking up the heading…</p>;
  if (pair.state === "error") return <p className="docs-note" role="alert">Could not look up that heading.</p>;
  const inTo = pair.data[1]?.blocks.some((block) => block.anchor === anchor) === true;
  const inFrom = pair.data[0]?.blocks.some((block) => block.anchor === anchor) === true;
  if (!inTo && !inFrom) return <p className="docs-note" role="status">That heading is absent from both versions.</p>;
  const version = inTo ? to : from;
  return (
    <p className="docs-note" role="status">
      Headings open in the Read view.{" "}
      <DocLink href={docsHref(summary.id, { version, anchor })}>Open this heading in v{version}</DocLink>
    </p>
  );
}

function SourceChanges({ source, id, from, to, location }: { source: DocsSource; id: string; from: number; to: number; location: DocsLocation }): ReactElement {
  const diff = useLoad(`diff:${id}:${from}:${to}`, () => source.diff(id, from, to));
  if (diff.state === "loading") return <p className="docs-note">Loading…</p>;
  if (diff.state === "error" || diff.data === null) return <p className="docs-note" role="alert">Those versions cannot be compared.</p>;
  return <DiffView source={source} diff={diff.data} pair={{ docId: id, from, to }} target={{ anchor: location.anchor, key: location }} />;
}
