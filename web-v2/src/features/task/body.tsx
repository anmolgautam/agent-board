import { createContext, useContext, type ReactNode } from "react";
import { Markdown } from "../../components/markdown";

export interface BodyOptions {
  /** Maximum visible lines, for snippets such as the decision question. */
  clamp?: number;
}

/** Turns a message's raw text into its body block. Every string is data, never parsed as HTML. */
export type RenderBody = (text: string, options?: BodyOptions) => ReactNode;

/** The shared safe Markdown subset: links open only http and https, raw HTML stays text. */
const markdownBody: RenderBody = (text, options = {}) => <Markdown text={text} clamp={options.clamp} />;

/**
 * Every body on the task page (messages, answers, verdicts, the brief and the decision question)
 * comes from this renderer. Tests may provide a stand-in to count or mark the bodies.
 */
export const BodyRenderer = createContext<RenderBody>(markdownBody);

export function useBody(): RenderBody {
  return useContext(BodyRenderer);
}
