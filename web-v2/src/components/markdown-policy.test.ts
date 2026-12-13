import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { expect, it } from "vitest";

const SOURCE = fileURLToPath(new URL("../", import.meta.url));
const DOM_HTML_MEMBERS = new Set(["innerHTML", "dangerouslySetInnerHTML"]);
const MARKED_HTML_MEMBERS = new Set(["parse", "parseInline", "Renderer", "Parser"]);
const MARKED_LEXER_EXPORTS = new Set(["Lexer", "Tokenizer"]);

function isMarkedModuleAccess(node: ts.StringLiteralLike): boolean {
  if (node.text !== "marked" && !node.text.startsWith("marked/")) return false;
  const parent = node.parent;
  if (ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent) || ts.isExternalModuleReference(parent)) return true;
  return ts.isCallExpression(parent) && parent.arguments[0] === node && (
    parent.expression.kind === ts.SyntaxKind.ImportKeyword
    || (ts.isIdentifier(parent.expression) && parent.expression.text === "require")
  );
}

function isLexerImport(node: ts.StringLiteralLike): boolean {
  if (node.text !== "marked" || !ts.isImportDeclaration(node.parent)) return false;
  const clause = node.parent.importClause;
  const bindings = clause?.namedBindings;
  return clause !== undefined && clause.name === undefined && bindings !== undefined && ts.isNamedImports(bindings)
    && bindings.elements.every((item) => clause.isTypeOnly || item.isTypeOnly || MARKED_LEXER_EXPORTS.has((item.propertyName ?? item.name).text));
}

function forbiddenUsage(node: ts.Node): string | undefined {
  if (ts.isIdentifier(node) && DOM_HTML_MEMBERS.has(node.text)) return node.text;
  if (ts.isStringLiteralLike(node)) {
    if (DOM_HTML_MEMBERS.has(node.text) && (ts.isElementAccessExpression(node.parent) || ts.isPropertyAssignment(node.parent)
      || ts.isBindingElement(node.parent))) return node.text;
    if (isMarkedModuleAccess(node) && !isLexerImport(node)) return "Marked module access";
  }
  if ((ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node))
    && ts.isIdentifier(node.expression) && node.expression.text === "marked") {
    const member = ts.isPropertyAccessExpression(node) ? node.name : node.argumentExpression;
    if ((ts.isIdentifier(member) || ts.isStringLiteralLike(member)) && MARKED_HTML_MEMBERS.has(member.text)) return `marked.${member.text}`;
  }
  return undefined;
}

function violations(filename: string, text: string): string[] {
  const source = ts.createSourceFile(filename, text, ts.ScriptTarget.Latest, true);
  const problems: string[] = [];
  function visit(node: ts.Node): void {
    const reason = forbiddenUsage(node);
    if (reason !== undefined) {
      const { line } = source.getLineAndCharacterOfPosition(node.getStart(source));
      problems.push(`${filename}:${line + 1} ${reason}`);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  return problems;
}

it.each([
  ["node.innerHTML = value", "innerHTML"],
  ["node['innerHTML'] = value", "innerHTML"],
  ["<p dangerouslySetInnerHTML={{ __html: value }} />", "dangerouslySetInnerHTML"],
  ["marked.parse(value)", "marked.parse"],
  ["marked['Parser'].parse(value)", "marked.Parser"],
  ["import { Renderer } from 'marked'", "Marked module access"],
  ["import { Parser as Other } from 'marked'", "Marked module access"],
  ["import { marked as parser } from 'marked'", "Marked module access"],
  ["import * as parser from 'marked'", "Marked module access"],
  ["export { parse } from 'marked'", "Marked module access"],
  ["const parser = require('marked')", "Marked module access"],
  ["const parser = await import('marked/lib/marked.esm.js')", "Marked module access"],
])("rejects %s", (snippet, reason) => {
  expect(violations("snippet.tsx", snippet)).toEqual([`snippet.tsx:1 ${reason}`]);
});

it("allows the lexer, tokenizer and token types", () => {
  expect(violations("snippet.tsx", "import { Lexer, Tokenizer, type Tokens } from 'marked'; Lexer.lex(text)")).toEqual([]);
});

it("keeps HTML insertion and Marked HTML APIs out of production source", () => {
  const problems = readdirSync(SOURCE, { encoding: "utf8", recursive: true })
    .filter((name) => /\.[cm]?[jt]sx?$/.test(name) && !/(?:\.test\.|\.spec\.|(?:^|[/\\])(?:\.env|[^/\\]*test[-_.]setup))/.test(name))
    .flatMap((name) => violations(name, readFileSync(join(SOURCE, name), "utf8")));
  expect(problems).toEqual([]);
});
