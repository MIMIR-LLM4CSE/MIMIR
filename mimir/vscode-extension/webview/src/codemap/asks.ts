// What the map may ask the model: the prompts the server's state offers as actions. The
// tab names one and adds what the reader chose; the server words it.
import { esc } from "./format";

/** A prompt a state offers, with the args the server fixed. */
export interface Ask { id: string; prompt: string; args?: Record<string, unknown> }

/** The offer *id* among *actions*, or null when none is made. */
export function askOf(actions: Ask[] | undefined, id: string): Ask | null {
  return actions?.find((a) => a.id === id && !!a.prompt) ?? null;
}

/** What the tab sends the host for *ask*: its prompt and args, the reader's added. */
export function asked(ask: Ask, args: Record<string, unknown> = {}): { type: "prompt"; prompt: string; args: Record<string, unknown> } {
  return { type: "prompt", prompt: ask.prompt, args: { ...args, ...ask.args } };
}

/** A button's attribute carrying *ask*, for the tab's click handler (`fromButton`). */
export function askAttr(ask: Ask, args: Record<string, unknown> = {}): string {
  return ' data-ask="' + esc(JSON.stringify(asked(ask, args))) + '"';
}

/** What a button made with `askAttr` sends; null for one without. */
export function fromButton(el: HTMLElement): ReturnType<typeof asked> | null {
  try {
    const m = JSON.parse(el.dataset.ask ?? "");
    return m && typeof m.prompt === "string" ? asked({ id: "", prompt: m.prompt }, m.args ?? {}) : null;
  } catch {
    return null;
  }
}
