import { createContext, useContext, type ReactNode } from "react";
import { Markdown } from "../../components/markdown";

/**
 * Turns a message's raw text into its body block. Every string is data, never parsed as HTML. Bodies
 * always render whole; a box that shows fewer lines clips the rendered body (`clip.ts`).
 */
export type RenderBody = (text: string) => ReactNode;

/** The shared safe Markdown subset: links open only http and https, raw HTML stays text. */
const markdownBody: RenderBody = (text) => <Markdown text={text} mentions />;

/**
 * Every body on the task page (messages, answers, verdicts, the brief and the decision question)
 * comes from this renderer. Tests may provide a stand-in to count or mark the bodies.
 */
export const BodyRenderer = createContext<RenderBody>(markdownBody);

export function useBody(): RenderBody {
  return useContext(BodyRenderer);
}
