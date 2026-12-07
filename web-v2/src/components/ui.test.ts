import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Avatar } from "./ui/avatar";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "./ui/card";
import { ScrollArea } from "./ui/scroll-area";
import { Tooltip } from "./ui/tooltip";

describe("ui copies", () => {
  it("renders with classes and no style attribute", () => {
    const html = renderToStaticMarkup(
      createElement(
        Card,
        null,
        createElement(CardHeader, null, createElement(CardTitle, null, "T71")),
        createElement(
          CardContent,
          null,
          createElement(Avatar, { name: "codex-a" }),
          createElement(Badge, null, "410715b"),
          createElement(Button, { variant: "outline" }, "Open"),
          createElement(ScrollArea, null, "notes"),
          createElement(Tooltip, { label: "Merge", tip: "Command line only" }),
        ),
      ),
    );
    expect(html).toContain("T71");
    expect(html).not.toContain("style=");
    expect(html).toContain('data-slot="14"');
    expect(html).toContain("410715b");
  });
});
