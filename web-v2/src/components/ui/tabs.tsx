import { createContext, useContext, useState, type ReactElement, type ReactNode } from "react";
import { nextIndex } from "../../next-index";
import { cn } from "../../lib/utils";

const TabsContext = createContext<{ value: string; setValue: (value: string) => void } | null>(null);

function useTabs(): { value: string; setValue: (value: string) => void } {
  const context = useContext(TabsContext);
  if (context === null) throw new Error("Tabs parts must sit inside Tabs");
  return context;
}

export function Tabs({ defaultValue, children }: { defaultValue: string; children: ReactNode }): ReactElement {
  const [value, setValue] = useState(defaultValue);
  return (
    <TabsContext.Provider value={{ value, setValue }}>
      <div>{children}</div>
    </TabsContext.Provider>
  );
}

export function TabsList({ label, children }: { label: string; children: ReactNode }): ReactElement {
  return (
    <div role="tablist" aria-label={label} className="flex gap-1">
      {children}
    </div>
  );
}

export function TabsTrigger({ value, children }: { value: string; children: ReactNode }): ReactElement {
  const tabs = useTabs();
  const selected = tabs.value === value;
  return (
    <button
      type="button"
      role="tab"
      id={`tab-${value}`}
      aria-controls={`panel-${value}`}
      aria-selected={selected}
      tabIndex={selected ? 0 : -1}
      className={cn("rounded-[var(--radius-row)] px-2 py-1 capitalize", selected ? "bg-[var(--s3)]" : undefined)}
      onClick={() => tabs.setValue(value)}
      onKeyDown={(event) => {
        const list = event.currentTarget.parentElement;
        if (list === null) return;
        const buttons = [...list.querySelectorAll<HTMLButtonElement>("[role='tab']")];
        const next = nextIndex(buttons.indexOf(event.currentTarget), buttons.length, event.key);
        if (next === null) return;
        event.preventDefault();
        const target = buttons[next];
        target?.focus();
        target?.click();
      }}
    >
      {children}
    </button>
  );
}

export function TabsContent({ value, children }: { value: string; children: ReactNode }): ReactElement {
  const tabs = useTabs();
  return (
    <div
      role="tabpanel"
      id={`panel-${value}`}
      aria-labelledby={`tab-${value}`}
      hidden={tabs.value !== value}
      className="mt-2 text-[var(--t2)]"
    >
      {children}
    </div>
  );
}
