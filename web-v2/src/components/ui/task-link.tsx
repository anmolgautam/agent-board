import { Link } from "../../app/router";
export function TaskLink({
  id,
  inline = false,
  href,
  className = "",
}: {
  id: string;
  inline?: boolean;
  href?: string;
  className?: string;
}) {
  if (!/^T\d+$/.test(id)) return <span className={className}>{id}</span>;
  const style = "task-link " + className;
  if (inline) return <span className={style}>{id}</span>;
  const props = { className: style, "aria-label": "Open task " + id };
  return href ? (
    <a href={href} {...props}>
      {id}
    </a>
  ) : (
    <Link to={{ view: "workspace", taskId: id }} {...props}>
      {id}
    </Link>
  );
}
