/** A model's name as shown: the last segment of a repository path or a file path. */
export function modelDisplayName(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "MIMIR";
  return trimmed.replace(/\\/g, "/").split("/").filter(Boolean).pop() ?? trimmed;
}
