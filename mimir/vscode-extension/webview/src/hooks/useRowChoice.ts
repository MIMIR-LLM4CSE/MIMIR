import { createContext, useContext, useState } from "react";

/** What the reader opened or closed in the steps of one conversation. Held by the thread: a
 *  step is drawn anew when it ends, and when its fold is opened again. */
export const RowChoices = createContext<Map<string, boolean | null> | null>(null);

/** Whether the reader opened (true) or closed (false) what *key* names, null while they did
 *  neither. Found again when the step is drawn anew. */
export function useRowChoice(key: string): [boolean | null, (next: boolean | null) => void] {
  const kept = useContext(RowChoices);
  const [choice, setChoice] = useState(() => kept?.get(key) ?? null);
  return [choice, (next) => {
    kept?.set(key, next);
    setChoice(next);
  }];
}
