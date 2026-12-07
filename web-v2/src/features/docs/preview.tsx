import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import { DocsTab } from "./docs-page";
import { createFixtureSource } from "./fixture";
import { hostileSource, lines } from "./fixture/hostile";
import { DOCS_V3 } from "./fixture/sources";

/** `?preview=parts`: a 1,500-line edit on both versions of DOC-5, so the screenshots show multiple Source pages. */
const parts = {
  name: "parts",
  fromMd: lines(1500, (i) => `Step ${i + 1}: the builder runs the suite and posts the result.`),
  toMd: lines(1500, (i) => `Step ${i + 1}: the builder runs the full suite and posts the exact result.`),
};

/** `?preview=card`: DOC-5 v4 with a list too large for a page between ordinary blocks, for the card and raw view. */
const card = {
  name: "card",
  fromMd: DOCS_V3,
  toMd: [
    "# Docs and attachments",
    "",
    "## Run log",
    "",
    "Every step the builder ran, one item per step. The list is longer than one page, so Read shows it as a card.",
    "",
    lines(20_000, (i) => `- step-${i + 1}: \`board run T93 -- npx vitest run\` passed in ${(i % 37) + 3} s`),
    "",
    "## After the log",
    "",
    "The rest of the document renders as usual.",
  ].join("\n"),
};

/** `?preview=budget`: 2,000 unrelated lines on each side, at the fixture's Source line-pair limit. */
const budget = {
  name: "budget",
  fromMd: lines(2000, (i) => `alpha${i} beta${i} gamma${i} delta${i} eps${i}`),
  toMd: lines(2000, (i) => `zeta${i} eta${i} theta${i} iota${i} kappa${i}`),
};

const modes = { parts, card, budget } as const;
const mode = new URLSearchParams(window.location.search).get("preview");
const source = mode !== null && mode in modes ? hostileSource(modes[mode as keyof typeof modes]) : createFixtureSource();
const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <DocsTab source={source} />
  </StrictMode>,
);
