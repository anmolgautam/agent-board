// STUBS. The other screens are mounted for real in `../app.tsx`. What remains:
//   ActivityStub  -> ActivityView from features/activity  (owner page v2, U5). Mounted at /activity: swap the
//                    `ActivityView: ActivityStub` default in ../app.tsx for the import, then delete this stub.
//   AllTasksStub  -> AllTasksView from features/all-tasks (owner page v2, U6). Mounted at /all: same swap.
//   DocsStub      -> DocsTab      from features/docs/docs-page   (T93, e-2620). It must take `{ route }`
//                    (../view-route.ts) and stop writing history itself; that adapter lands in S4 part 2
//                    inside features/docs/, after T90 and T93 merge.
import type { ReactElement } from "react";
import type { ViewRoute } from "../view-route";

function Stub({ name, children, data }: { name: string; children?: React.ReactNode; data?: Record<string, string | undefined> }): ReactElement {
  const attrs = Object.fromEntries(Object.entries(data ?? {}).map(([key, value]) => [`data-${key}`, value]));
  return (
    <div className="m-5 rounded-[var(--radius-card)] border border-dashed border-[var(--hair-2)] p-4" data-stub={name} {...attrs}>
      <p className="mono text-[11.5px] text-t3">Placeholder for {name}</p>
      {children}
    </div>
  );
}

/** Shows exactly what the Docs tab receives through the route contract. */
export function DocsStub({ route }: { route: ViewRoute }): ReactElement {
  const docId = route.params.id;
  const search = route.search.toString();
  return (
    <Stub name="the Docs tab" data={{ doc: docId, search: search || undefined, anchor: route.hash || undefined }}>
      <h2 className="title mt-2 text-[16px] font-semibold">Docs</h2>
      {docId ? <p className="mt-1 text-t2">Doc: {docId}</p> : null}
    </Stub>
  );
}

/** Stands in for `<ActivityView board />` until it lands. */
export function ActivityStub({ board }: { board: string }): ReactElement {
  return <Stub name="Activity" data={{ board }} />;
}

/** Stands in for `<AllTasksView board />` until it lands. Shows the view-owned filter it would receive. */
export function AllTasksStub({ board, route }: { board: string; route: ViewRoute }): ReactElement {
  const search = route.search.toString();
  return <Stub name="All tasks" data={{ board, search: search || undefined }} />;
}
