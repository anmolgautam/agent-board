export function filterTasks<T extends { id: string; title: string }>(tasks: T[], query: string): T[] {
  const needle = query.trim().toLowerCase();
  if (needle.length === 0) return tasks;
  return tasks.filter((task) => `${task.id} ${task.title}`.toLowerCase().includes(needle));
}
