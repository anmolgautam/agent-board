import { Component, createRef, type ReactNode } from "react";

interface Props {
  busy: boolean;
  children: ReactNode;
}

const feedFocusTarget = '[role="alert"] button, a.a-title, [data-anchor]';

interface FocusSnapshot {
  element: Element;
  group: string | undefined;
}

/** Sample focus just before React changes the DOM, including transitions through the first-window alert and skeleton. */
export class ActivityRegion extends Component<Props> {
  private readonly section = createRef<HTMLElement>();

  override getSnapshotBeforeUpdate(): FocusSnapshot | null {
    const element = document.activeElement;
    if (!element || !this.section.current?.contains(element)) return null;
    return { element, group: element.closest<HTMLElement>("[data-anchor-group]")?.dataset.anchorGroup };
  }

  override componentDidUpdate(previous: Props, _state: unknown, snapshot: FocusSnapshot | null): void {
    const root = this.section.current;
    if (!snapshot || !root) return;
    if (snapshot.element === root && document.activeElement === root && previous.busy && !this.props.busy) {
      // The region held focus while the first window was loading.
      root.querySelector<HTMLElement>(feedFocusTarget)?.focus();
      return;
    }
    if (snapshot.element.isConnected || (document.activeElement && document.activeElement !== document.body)) return;
    const group = snapshot.group === undefined ? undefined : [...root.querySelectorAll<HTMLElement>("[data-anchor-group]")]
      .find((node) => node.dataset.anchorGroup === snapshot.group);
    const target = group?.querySelector<HTMLElement>(".a-more") ?? group?.querySelector<HTMLElement>("a.a-title, [data-anchor]")
      ?? root.querySelector<HTMLElement>(feedFocusTarget) ?? root;
    target.focus();
  }

  override render(): ReactNode {
    return (
      <section ref={this.section} className="act" aria-label="Activity" aria-busy={this.props.busy} tabIndex={-1}>
        {this.props.children}
      </section>
    );
  }
}
