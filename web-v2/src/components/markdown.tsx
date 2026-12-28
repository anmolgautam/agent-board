import { Lexer, Tokenizer, type MarkedToken, type Token, type Tokens } from "marked";
import { Fragment, useCallback, useMemo, useRef, type JSX, type ReactNode } from "react";
import { useClampEnd } from "./clamp-end";
import { BoardText } from "./ui/board-text";

const MAX_NESTING = 32;
const SNIPPET_BYTES = 4 * 1024;
const NAMED_REFERENCES: Readonly<Record<string, string>> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0" };
const REFERENCE = /&(#(?:[xX][\da-fA-F]+|\d+)|amp|lt|gt|quot|apos|nbsp);/g;
const BARE_WEB_URL = /(?<![\w@])https?:\/\/[^\s<>"'`]+/gi;
const TRAILING_PUNCTUATION = /[.,:;!?]+$/;

// Two stars open bold before a word: not inside a name, and not in a file pattern (a slash, dot or star beside them).
const OPENS_BOLD = /^\*\*(?![\s*/.])/;
const INSIDE_A_NAME = /[\w/\\]$/;
const NAME_GOES_ON = /^(?:[\w/]|\.\w)/;

class SubsetTokenizer extends Tokenizer {
  private nesting = 0;

  /**
   * Bold with two stars, and nothing else: agents write file patterns and names (`src/*.py`, `some_name_here`)
   * without code marks, so single stars and underscores stay text and no pattern loses a character.
   */
  override emStrong(src: string, maskedSrc: string, prevChar = ""): Tokens.Strong | undefined {
    if (!OPENS_BOLD.test(src) || INSIDE_A_NAME.test(prevChar)) return undefined;
    // The mask hides code, links and escaped marks, and ends where the source ends.
    const masked = maskedSrc.slice(-src.length);
    for (let at = masked.indexOf("**", 3); at !== -1; at = masked.indexOf("**", at + 2)) {
      const before = src.charAt(at - 1);
      if (/[^\s/]/.test(before) && !NAME_GOES_ON.test(src.slice(at + 2, at + 4))) {
        const text = src.slice(2, at);
        return { type: "strong", raw: src.slice(0, at + 2), text, tokens: this.lexer.inlineTokens(text) };
      }
      // Another passage opens first: this one was never closed.
      if (!INSIDE_A_NAME.test(before) && OPENS_BOLD.test(src.slice(at))) return undefined;
    }
    return undefined;
  }

  override blockquote(source: string): Tokens.Blockquote | undefined {
    return this.nested(() => super.blockquote(source));
  }

  override list(source: string): Tokens.List | undefined {
    return this.nested(() => super.list(source));
  }

  private nested<T>(tokenize: () => T): T {
    // Both tokenizers can re-enter while lexing their contents or a continuation.
    if (this.nesting >= MAX_NESTING) throw new RangeError("Markdown nesting limit exceeded");
    this.nesting += 1;
    try {
      return tokenize();
    } finally {
      this.nesting -= 1;
    }
  }
}

/** Opens a valid absolute web URL and keeps other destinations as plain labels. */
export function SafeLink({ href, children }: { href: string; children: ReactNode }): JSX.Element {
  if (!/^https?:\/\//i.test(href) || !URL.canParse(href)) return <>{children}</>;
  return (
    <a className="safe-link" href={href} target="_blank" rel="noopener noreferrer">
      {children}<span aria-hidden="true">{"\u00a0↗"}</span>
    </a>
  );
}

function lineBreaks(text: string, mentions = false): ReactNode {
  const lineText = (line: string): ReactNode => mentions && line.includes("@") ? <BoardText text={line} mentionsOnly /> : line;
  if (!text.includes("\n")) return lineText(text);
  return text.split("\n").map((line, index) => (
    <Fragment key={index}>{index > 0 && <br />}{lineText(line)}</Fragment>
  ));
}

function decodeReferences(source: string): string {
  return source.replace(REFERENCE, (_reference, name: string) => {
    if (!name.startsWith("#")) return NAMED_REFERENCES[name];
    const value = name.slice(1);
    const codePoint = /^x/i.test(value) ? Number.parseInt(value.slice(1), 16) : Number.parseInt(value, 10);
    if (codePoint === 0 || codePoint > 0x10ffff || (codePoint >= 0xd800 && codePoint <= 0xdfff)) return "\ufffd";
    return String.fromCodePoint(codePoint);
  });
}

function trimUrl(candidate: string): string {
  const url = candidate.replace(TRAILING_PUNCTUATION, "");
  if (!url.endsWith(")")) return url;
  let excess = 0;
  for (const character of url) {
    if (character === ")") excess += 1;
    if (character === "(") excess -= 1;
  }
  let end = url.length;
  while (excess > 0 && url[end - 1] === ")") {
    end -= 1;
    excess -= 1;
  }
  return url.slice(0, end).replace(TRAILING_PUNCTUATION, "");
}

function textWithLinks(text: string, mentions: boolean): ReactNode {
  const content: ReactNode[] = [];
  let end = 0;
  for (const match of text.matchAll(BARE_WEB_URL)) {
    const href = trimUrl(match[0]);
    content.push(
      <Fragment key={match.index}>
        {lineBreaks(text.slice(end, match.index), mentions)}<SafeLink href={href}>{href}</SafeLink>
      </Fragment>,
    );
    end = match.index + href.length;
  }
  if (content.length === 0) return lineBreaks(text, mentions);
  content.push(<Fragment key={end}>{lineBreaks(text.slice(end), mentions)}</Fragment>);
  return content;
}

function inline(tokens: Token[], { bareLinks = true, mentions = false } = {}): ReactNode {
  return tokens.map((entry, index) => {
    const token = entry as MarkedToken;
    let node: ReactNode;
    switch (token.type) {
      case "text": {
        // Decode the raw token once. Code and text inside literal HTML keep their source.
        const text = token.escaped ? token.raw : decodeReferences(token.raw);
        node = bareLinks && !token.escaped ? textWithLinks(text, mentions) : lineBreaks(text);
        break;
      }
      case "escape":
        node = lineBreaks(token.text);
        break;
      case "br":
        node = <br />;
        break;
      case "codespan":
        node = <code>{token.text}</code>;
        break;
      case "strong":
        node = <strong>{inline(token.tokens, { bareLinks, mentions })}</strong>;
        break;
      case "link":
        node = <SafeLink href={token.href}>{inline(token.tokens, { bareLinks: false })}</SafeLink>;
        break;
      default:
        node = lineBreaks(token.raw);
    }
    return <Fragment key={index}>{node}</Fragment>;
  });
}

/**
 * A block's inline content with its closing full stops in their own span. A line clamp that cuts right after the
 * block hides them (`useClampEnd`), so its ellipsis reads "ring…", never "ring.…". The text stays the same.
 */
function closing(tokens: Token[], mentions: boolean): ReactNode {
  const last = tokens.at(-1) as MarkedToken | undefined;
  if (last?.type === "strong") return <>{inline(tokens.slice(0, -1), { mentions })}<strong>{closing(last.tokens, mentions)}</strong></>;
  if (last?.type !== "text") return inline(tokens, { mentions });
  const raw = last.raw.trimEnd();
  const stops = /\.+$/.exec(raw)?.[0] ?? "";
  if (stops === "" || stops.length === raw.length) return inline(tokens, { mentions });
  const head = { ...last, raw: raw.slice(0, -stops.length) };
  return <>{inline([...tokens.slice(0, -1), head], { mentions })}<span className="markdown-stop">{stops}</span></>;
}

function literal(text: string): ReactNode {
  return <p className="markdown-literal">{text}</p>;
}

function blocks(tokens: Token[], mentions: boolean): ReactNode {
  return tokens.map((entry, index) => (
    <Fragment key={index}>{block(entry as MarkedToken, mentions)}</Fragment>
  ));
}

function block(token: MarkedToken, mentions: boolean): ReactNode {
  switch (token.type) {
    case "space":
    case "def":
      return null;
    case "heading":
      return <p className="markdown-heading">{closing(token.tokens, mentions)}</p>;
    case "paragraph":
      return <p>{closing(token.tokens, mentions)}</p>;
    case "text":
      return token.tokens ? closing(token.tokens, mentions) : lineBreaks(token.text);
    case "blockquote":
      return <blockquote>{blocks(token.tokens, mentions)}</blockquote>;
    case "list": {
      const items = token.items.map((item, index) => <li key={index}>{blocks(item.tokens, mentions)}</li>);
      return token.ordered ? <ol start={Number(token.start)}>{items}</ol> : <ul>{items}</ul>;
    }
    case "code":
      return token.codeBlockStyle === "indented" ? literal(token.raw) : <pre><code>{token.text}</code></pre>;
    default:
      return literal(token.raw.trimEnd());
  }
}

function renderMarkdown(text: string, mentions: boolean): ReactNode {
  const source = text.replace(/^\uFEFF/, "");
  let tokens: Token[];
  try {
    tokens = lexed(source);
  } catch {
    return literal(source);
  }
  return blocks(tokens, mentions);
}

function snippetSource(text: string): string {
  if (text.length <= SNIPPET_BYTES / 3) return text;
  const prefix = text.slice(0, SNIPPET_BYTES);
  const { read } = new TextEncoder().encodeInto(prefix, new Uint8Array(SNIPPET_BYTES));
  return read === text.length ? text : closeCut(prefix.slice(0, read));
}

const lexed = (source: string): Token[] => Lexer.lex(source, { gfm: false, tokenizer: new SubsetTokenizer() });

/** The closing marks at the very end of the source: "**" after bold, "`" after code, "`**" after code in bold. */
function endMarks(tokens: Token[]): string {
  const last = tokens.at(-1) as MarkedToken | undefined;
  if (last === undefined) return "";
  if (last.type === "codespan") return "`";
  if (last.type === "list") return endMarks(last.items.at(-1)?.tokens ?? []);
  const inner = "tokens" in last && Array.isArray(last.tokens) ? endMarks(last.tokens) : "";
  return last.type === "strong" ? `${inner}**` : inner;
}

/** Text that was cut may end inside a mark: close the open bold or code, keep a link's words, drop half a mark. */
function closeCut(cut: string): string {
  const source = cut.replace(/\[([^\]\n]*)(?:\](?:\([^)\n]*)?)?$/, "$1").replace(/\s*\*+$/, "");
  const block = source.slice(source.lastIndexOf("\n\n") + 1);
  if (!block.includes("**") && !block.includes("`")) return source;
  try {
    return source + (["`**", "**", "`"].find((close) => endMarks(lexed(block + close)) === close) ?? "");
  } catch {
    return source;
  }
}

function tokenProse(tokens: Token[]): string {
  return tokens.map((entry) => {
    const token = entry as MarkedToken;
    if (token.type === "list") return token.items.map((item) => tokenProse(item.tokens)).join(" ") + " ";
    if (token.type === "space" || token.type === "br" || token.type === "hr") return " ";
    if (token.type === "code") return token.text + " ";
    if (token.type === "codespan") return token.text;
    if ("tokens" in token && Array.isArray(token.tokens)) {
      const prose = tokenProse(token.tokens);
      return token.type === "paragraph" || token.type === "heading" || token.type === "blockquote" ? prose + " " : prose;
    }
    return "text" in token && typeof token.text === "string" ? decodeReferences(token.text) : token.raw;
  }).join("");
}

/**
 * Extracts readable text for a short label without rendering HTML or exposing Markdown link targets. `cut` says the
 * text already lost its end, so a mark left open there is closed instead of shown.
 */
export function markdownLabel(text: string, { cut = false }: { cut?: boolean } = {}): string {
  const whole = snippetSource(text.replace(/^\uFEFF/, ""));
  const source = cut ? closeCut(whole) : whole;
  try {
    return tokenProse(lexed(source)).replace(/\s+/g, " ").trim();
  } catch {
    return source.replace(/\s+/g, " ").trim();
  }
}

/** Renders the owner's Markdown subset as React elements. */
export function Markdown({ text, clamp, mentions = false }: { text: string; clamp?: number; mentions?: boolean }): JSX.Element {
  const lines = clamp !== undefined && Number.isInteger(clamp) && clamp > 0 ? clamp : undefined;
  const source = lines === undefined ? text : snippetSource(text);
  const content = useMemo(() => renderMarkdown(source, mentions), [source, mentions]);
  const box = useRef<HTMLDivElement | null>(null);
  useClampEnd(box, lines !== undefined, content);
  const setClamp = useCallback((node: HTMLDivElement | null) => {
    box.current = node;
    if (node === null) return;
    if (lines === undefined) node.style.removeProperty("--markdown-clamp");
    else node.style.setProperty("--markdown-clamp", String(lines));
  }, [lines]);
  return <div className="markdown" data-clamped={lines !== undefined || undefined} ref={setClamp}>{content}</div>;
}
