import { useLayoutEffect, useRef, type ElementType, type ReactElement, type ReactNode } from "react";

/**
 * An element whose CSS custom properties are set through the CSSOM, so no `style` attribute is
 * written and the page's strict style policy holds. `vars` values are numbers (unitless).
 */
export function Var({ as: Tag = "div", vars, children, ...rest }: { as?: ElementType; vars: Record<string, number>; children?: ReactNode } & Record<string, unknown>): ReactElement {
  const ref = useRef<HTMLElement>(null);
  const key = JSON.stringify(vars);
  useLayoutEffect(() => {
    for (const [name, value] of Object.entries(JSON.parse(key) as Record<string, number>)) ref.current?.style.setProperty(name, String(value));
  }, [key]);
  return (
    <Tag ref={ref} {...rest}>
      {children}
    </Tag>
  );
}
