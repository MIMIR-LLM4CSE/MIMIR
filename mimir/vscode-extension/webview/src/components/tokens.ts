// How a step's size in the context is written: short on its line, in full in the tooltip.

import type { CallTokens } from "../types";

/** "820 tok", "1.2k tok", "34k tok". */
export function formatTokens(n: number): string {
  if (n < 1000) return `${n} tok`;
  const k = n / 1000;
  return `${k < 9.95 ? k.toFixed(1) : Math.round(k)}k tok`;
}

/** The size of text still streaming, before the server has counted it. */
export const estimateTokens = (text: string): number => Math.ceil(text.length / 4);

export const totalTokens = (t: CallTokens | undefined): number => (t ? t.call + t.result : 0);

/** Where a call's tokens go: what the model wrote, and what it read back. */
export function callTokensDetail(t: CallTokens): string {
  const n = (x: number) => x.toLocaleString("en-US");
  if (!t.result) return `About ${n(t.call)} tokens of context for the call`;
  return `About ${n(totalTokens(t))} tokens of context: ${n(t.call)} for the call, ${n(t.result)} for its result`;
}
