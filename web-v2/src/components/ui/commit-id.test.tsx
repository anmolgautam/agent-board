// @vitest-environment happy-dom
import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { CommitId } from "./commit-id";

afterEach(cleanup);
const sha = "5984b0b3c1d2e4f5a6b7c8d9e0f1a2b3c4d5e6f7";

it.each([["under_review", "Under review"], ["reviewed", "Reviewed"], ["merged", "Merged"]] as const)(
  "says that a commit is %s, and gives a screen reader the full id once",
  (kind, word) => {
    const { container } = render(<CommitId sha={sha} kind={kind} />);
    const seen = [...container.querySelectorAll('[aria-hidden="true"]')].map((node) => node.textContent).join(" ");
    expect(seen).toBe(`5984b0b ${word}`);
    expect(container.querySelector(".sr-only")?.textContent).toBe(`${word}: commit ${sha}`);
  },
);
