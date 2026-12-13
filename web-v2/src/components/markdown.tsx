import { Lexer, Tokenizer, type MarkedToken, type Token, type Tokens } from "marked";
import { Fragment, useCallback, useMemo, type JSX, type ReactNode } from "react";

const HEADINGS = ["h1", "h2", "h3", "h4", "h5", "h6"] as const;
const MAX_NESTING = 32;

class SubsetTokenizer extends Tokenizer {
  private nesting = 0;

  override emStrong(): undefined {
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
      {children}<span aria-hidden="true"> ↗</span>
    </a>
  );
}

function lineBreaks(text: string): ReactNode {
  if (!text.includes("\n")) return text;
  return text.split("\n").map((line, index) => (
    <Fragment key={index}>{index > 0 && <br />}{line}</Fragment>
  ));
}

function inline(tokens: Token[]): ReactNode {
  return tokens.map((entry, index) => {
    const token = entry as MarkedToken;
    let node: ReactNode;
    switch (token.type) {
      case "text":
      case "escape":
        node = lineBreaks(token.text);
        break;
      case "br":
        node = <br />;
        break;
      case "codespan":
        node = <code>{token.text}</code>;
        break;
      case "link":
        node = <SafeLink href={token.href}>{inline(token.tokens)}</SafeLink>;
        break;
      default:
        node = lineBreaks(token.raw);
    }
    return <Fragment key={index}>{node}</Fragment>;
  });
}

function literal(text: string): ReactNode {
  return <p className="markdown-literal">{text}</p>;
}

function blocks(tokens: Token[]): ReactNode {
  return tokens.map((entry, index) => (
    <Fragment key={index}>{block(entry as MarkedToken)}</Fragment>
  ));
}

function block(token: MarkedToken): ReactNode {
  switch (token.type) {
    case "space":
    case "def":
      return null;
    case "heading": {
      const Heading = HEADINGS[token.depth - 1];
      return <Heading>{inline(token.tokens)}</Heading>;
    }
    case "paragraph":
      return <p>{inline(token.tokens)}</p>;
    case "text":
      return token.tokens ? inline(token.tokens) : lineBreaks(token.text);
    case "blockquote":
      return <blockquote>{blocks(token.tokens)}</blockquote>;
    case "list": {
      const items = token.items.map((item, index) => <li key={index}>{blocks(item.tokens)}</li>);
      return token.ordered ? <ol start={Number(token.start)}>{items}</ol> : <ul>{items}</ul>;
    }
    case "code":
      return token.codeBlockStyle === "indented" ? literal(token.raw) : <pre><code>{token.text}</code></pre>;
    default:
      return literal(token.raw.trimEnd());
  }
}

function renderMarkdown(text: string): ReactNode {
  const source = text.replace(/^\uFEFF/, "");
  try {
    return blocks(Lexer.lex(source, { gfm: false, tokenizer: new SubsetTokenizer() }));
  } catch (error) {
    // Preserve the source as text when lexing reaches a nesting limit.
    if (error instanceof RangeError) return literal(source);
    throw error;
  }
}

/** Renders the owner's Markdown subset as React elements. */
export function Markdown({ text, clamp }: { text: string; clamp?: number }): JSX.Element {
  const content = useMemo(() => renderMarkdown(text), [text]);
  const lines = clamp !== undefined && Number.isInteger(clamp) && clamp > 0 ? clamp : undefined;
  const setClamp = useCallback((node: HTMLDivElement | null) => {
    if (node === null) return;
    if (lines === undefined) node.style.removeProperty("--markdown-clamp");
    else node.style.setProperty("--markdown-clamp", String(lines));
  }, [lines]);
  return <div className="markdown" data-clamped={lines !== undefined || undefined} ref={setClamp}>{content}</div>;
}
