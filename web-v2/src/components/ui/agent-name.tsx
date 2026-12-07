import { agentHue } from "../../lib/agent-colour";
export function AgentName({
  name,
  header = false,
  mention = false,
  className = "",
}: {
  name: string;
  header?: boolean;
  mention?: boolean;
  className?: string;
}) {
  return (
    <span
      className={[
        "agent-name",
        agentHue(name),
        header && "agent-name-header",
        mention && "mention-pill",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {mention ? "@" + name : name}
    </span>
  );
}
