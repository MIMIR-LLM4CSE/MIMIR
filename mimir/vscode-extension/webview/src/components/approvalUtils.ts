// What an approval mode answers for, read off the card it would answer.

import type { ApprovalMessage, ApprovalMode } from "../types";

/** Whether *mode* answers for the call behind *card*: `auto` for everything inside the
 *  workspace, a write where code runs later included, `auto_all` for the outside too. */
export function modeCovers(
  mode: ApprovalMode, card: Pick<ApprovalMessage, "oow_paths" | "oow_path" | "path_tag">,
): boolean {
  if (mode !== "auto") return mode === "auto_all";
  const held = (card.oow_paths?.length ?? 0) > 0 || Boolean(card.oow_path);
  return !held || card.path_tag === "runs code later";
}
