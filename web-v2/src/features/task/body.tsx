import { createContext, useContext, type ReactNode } from "react";
import { BoardText } from "../../components/ui/board-text";

export interface BodyOptions {
  /** Agent names the text embeds, styled as names. */
  names?: readonly (string | null)[];
  /** Maximum visible lines, for snippets such as the decision question. */
  clamp?: number;
}

/** Turns a message's raw text into its body block. Every string is data, rendered as text nodes. */
export type RenderBody = (text: string, options?: BodyOptions) => ReactNode;

/** Plain text with line breaks kept and `@name` and task references decorated. Never parsed as HTML. */
export const plainBody: RenderBody = (text, options = {}) => (
  <p className="task-plain" data-clamp={options.clamp}>
    <BoardText text={text} names={options.names} />
  </p>
);

/**
 * The seam for message bodies. Every body on the task page (messages, answers, verdicts, the brief
 * and the decision question) comes from this renderer, so the safe Markdown renderer plugs in here.
 */
export const BodyRenderer = createContext<RenderBody>(plainBody);

export function useBody(): RenderBody {
  return useContext(BodyRenderer);
}
