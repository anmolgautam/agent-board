import type { ReactElement } from "react";
import { ActivityBurst } from "./components/activity-burst";
import { AppShell } from "./components/app-shell";
import { CommandMenu } from "./components/command-menu";
import { StageChips } from "./components/stage-chips";
import { Timeline } from "./components/timeline";
import { Typing } from "./components/typing";
import { Avatar } from "./components/ui/avatar";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";
import { ScrollArea } from "./components/ui/scroll-area";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./components/ui/tabs";
import { Tooltip } from "./components/ui/tooltip";
import { ThemeToggle } from "./components/theme-toggle";
import { WordReveal } from "./components/word-reveal";
import fixture from "./fixtures/t71.json";

const LIVE = "A new post reveals word by word until a click or a key shows the rest of the sentence at once. The unread words stay out of the page until then, including this longer tail so the skip is visible.";

const TASKS = Array.from({ length: 24 }, (_, index) => `Task row ${index + 1} stays in this column`);

export function Gallery(): ReactElement {
  return (
    <main className="mx-auto grid max-w-5xl gap-4 p-4">
      <header className="flex items-center justify-between gap-3">
        <h1 className="text-base font-semibold">Component gallery</h1>
        <ThemeToggle />
      </header>
      <div className="flex h-[22rem] flex-col">
      <AppShell
        pane="tasks"
        left={({ collapsed, toggle }) => (
          <Button aria-pressed={!collapsed} onClick={toggle}>Rail</Button>
        )}
        centre={
          <ul className="p-2">
            {TASKS.map((task) => (
              <li key={task} className="py-1">{task}</li>
            ))}
          </ul>
        }
        right={
          <div className="p-3">
            <p className="font-semibold">{fixture.title}</p>
            <StageChips />
            <p className="mt-3 text-[var(--t2)]">{fixture.latest}</p>
            <p className="mt-3 text-[var(--t2)]">The selected task keeps its own scroll. The task list beside it does too.</p>
            <p className="mt-3 text-[var(--t2)]">A second note sits below the verdict so this column overflows the shell.</p>
            <p className="mt-3 text-[var(--t2)]">A third note stays in the selected task, not in the page scroll.</p>
            <p className="mt-3 text-[var(--t2)]">A fourth note is here so the keyboard width change still leaves a scroller.</p>
          </div>
        }
      />
      </div>
      <p className="flex flex-wrap items-center gap-2">
        <Avatar name="reviewer-claude-2" />
        <Avatar name="cursor-1" />
        <Avatar name="observer" />
        <Avatar name="codex-a" />
        <Badge>410715b</Badge>
      </p>
      <Card>
        <CardHeader>
          <CardTitle>T71</CardTitle>
        </CardHeader>
        <CardContent>
          <Timeline items={fixture.milestones} />
        </CardContent>
      </Card>
      <ActivityBurst title={`T71 · ${fixture.events} events`} text={fixture.latest} />
      <Typing name="codex-a" />
      <WordReveal text={fixture.latest} live={false} />
      <WordReveal text={LIVE} live />
      <Tabs defaultValue="workspace">
        <TabsList label="Views">
          <TabsTrigger value="workspace">workspace</TabsTrigger>
          <TabsTrigger value="dashboard">dashboard</TabsTrigger>
          <TabsTrigger value="agents">agents</TabsTrigger>
        </TabsList>
        <TabsContent value="workspace">Showing workspace</TabsContent>
        <TabsContent value="dashboard">Showing dashboard</TabsContent>
        <TabsContent value="agents">Showing agents</TabsContent>
      </Tabs>
      <Tooltip label="Merge" tip="The merge stays on the command line." />
      <ScrollArea className="max-h-40 rounded-[var(--radius-row)] border border-[var(--hair)] p-2">
        <p>The columns scroll on their own. This area is the shared scroller.</p>
      </ScrollArea>
      <CommandMenu />
    </main>
  );
}
