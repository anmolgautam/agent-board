export function readRail(value: string | null): boolean {
  return value !== "closed";
}

export const CENTRE_MIN = 300;
export const CENTRE_MAX = 640;
export const CENTRE_DEFAULT = 364;
export const CENTRE_STEP = 16;

export function clampCentre(px: number): number {
  if (!Number.isFinite(px)) return CENTRE_DEFAULT;
  return Math.min(CENTRE_MAX, Math.max(CENTRE_MIN, Math.round(px)));
}

export function readCentre(value: string | null): number {
  if (value === null) return CENTRE_DEFAULT;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? clampCentre(parsed) : CENTRE_DEFAULT;
}

export function centreFromDrag(start: number, dx: number): number {
  return clampCentre(start + dx);
}

export function readStored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function storeChoice(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    return;
  }
}
