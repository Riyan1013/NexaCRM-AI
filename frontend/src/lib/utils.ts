export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(" ");
}

export function initials(first?: string | null, last?: string | null, fallback?: string | null): string {
  const a = first?.trim()?.[0] ?? "";
  const b = last?.trim()?.[0] ?? "";
  const out = `${a}${b}`.toUpperCase();
  if (out) return out;
  return (fallback?.trim()?.[0] ?? "?").toUpperCase();
}
