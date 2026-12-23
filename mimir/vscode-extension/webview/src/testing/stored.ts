import { planTranscript } from "../components/transcriptUtils";
import type { ChatMessage } from "../types";

/** *messages* as a transcript sent whole carries them. */
export function stored(messages: ChatMessage[]): ChatMessage[] {
  const { body } = planTranscript(messages, "s", null, true, () => "e");
  return "messages" in body ? body.messages : [];
}
