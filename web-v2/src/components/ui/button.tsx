import type { ButtonHTMLAttributes, ReactElement } from "react";
import { cn } from "../../lib/utils";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "default" | "outline" | "ghost";
};

const variants: Record<NonNullable<ButtonProps["variant"]>, string> = {
  default: "bg-[var(--accent)] text-[var(--on-accent)]",
  outline: "rounded-[var(--radius-row)] border border-[var(--hair-2)] bg-[var(--s3)] px-2 py-1",
  ghost: "rounded-[var(--radius-row)] px-2 py-1",
};

/** Class-only button. No style attribute: the content security policy forbids one. */
export function Button({ className, variant = "ghost", type = "button", ...props }: ButtonProps): ReactElement {
  return <button type={type} className={cn(variants[variant], className)} {...props} />;
}
