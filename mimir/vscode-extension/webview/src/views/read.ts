// Reading a state's data without trusting its shape: a server of another version, or a
// third party's, may leave a field out or give it another type.

export type Data = Record<string, unknown>;

export const obj = (v: unknown): Data =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Data) : {};
export const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
export const str = (v: unknown): string =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : "";
export const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
export const bool = (v: unknown): boolean => v === true;
