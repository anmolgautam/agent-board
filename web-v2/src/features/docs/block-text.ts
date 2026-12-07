import type { Block, InlineRun } from "./types";

export function runsText(runs: InlineRun[]): string {
  return runs.map((run) => (run.kind === "id" ? run.id : run.text)).join("");
}

/** Plain text of a block, for outdated-comment checks and block matching. */
export function blockText(block: Block): string {
  switch (block.kind) {
    case "heading":
    case "code":
      return block.text;
    case "paragraph":
      return runsText(block.runs);
    case "list":
      return block.items.map(runsText).join("\n");
    case "table":
      return [block.header, ...block.rows].map((row) => row.join("|")).join("\n");
  }
}
