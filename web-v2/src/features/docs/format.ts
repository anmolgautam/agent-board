import type { DocSummary, DocThread } from "./types";

export function bannerText(doc: DocSummary): string {
  switch (doc.status) {
    case "in_review": {
      const review = `v${doc.review_version ?? doc.current_version} in review${doc.reviewer !== null ? ` by ${doc.reviewer}` : ""}`;
      return doc.approved_version !== null ? `${review} · approved v${doc.approved_version}` : review;
    }
    case "approved":
      return `Approved v${doc.approved_version ?? doc.current_version}`;
    case "superseded":
      return "Superseded";
    case "draft":
      return `Draft v${doc.current_version}`;
  }
}

export function commentLabel(comment: Pick<DocThread, "version" | "outdated">): string {
  return comment.outdated ? `on v${comment.version} (outdated)` : `on v${comment.version}`;
}

export function defaultDiff(doc: DocSummary, base: "previous" | "approved"): { from: number; to: number } | null {
  const to = doc.current_version;
  if (base === "previous") return to > 1 ? { from: to - 1, to } : null;
  return doc.approved_version !== null && doc.approved_version < to ? { from: doc.approved_version, to } : null;
}

export function formatTime(seconds: number): string {
  return `${new Date(seconds * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
