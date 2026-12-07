/** The legacy board hashes lowercase ASCII identifiers with 32-bit FNV-1a. */
export function slotOf(name: string): number {
  let hash = 0x811c9dc5;
  for (const c of name.toLowerCase())
    hash = Math.imul(hash ^ c.charCodeAt(0), 0x01000193);
  return (hash >>> 0) % 16;
}
export function identitySlot(name: string): number | undefined {
  return /^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/i.test(name) &&
    !/^(owner|board|system|unknown|nobody|unassigned|coordinator|lead)$/i.test(
      name,
    )
    ? slotOf(name)
    : undefined;
}

export function agentHue(name: string): string {
  const slot = identitySlot(name);
  return slot === undefined ? "" : "ac-" + slot;
}
