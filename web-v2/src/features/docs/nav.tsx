import { createContext, useContext, type MouseEvent, type ReactElement, type ReactNode } from "react";

const NavContext = createContext<(href: string) => void>(() => undefined);
export const NavProvider = NavContext.Provider;

/** In-app link: plain left clicks navigate through history; modified clicks keep the browser default. */
export function DocLink({ href, children, className, current }: { href: string; children: ReactNode; className?: string; current?: boolean | "location" }): ReactElement {
  const navigate = useContext(NavContext);
  const onClick = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(href);
  };
  return (
    <a href={href} className={className} aria-current={current === true ? "page" : current || undefined} onClick={onClick}>
      {children}
    </a>
  );
}

export function useNavigate(): (href: string) => void {
  return useContext(NavContext);
}
