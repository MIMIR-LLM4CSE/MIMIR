// The two unions every message belongs to, and every type of the panel, from one import.

export * from "./connection";
export * from "./settings";
export * from "./turn";
export * from "./tools";
export * from "./prompts";
export * from "./jobs";
export * from "./session";
export * from "./panels";
export * from "./editor";
export * from "./chat";

import type { AutoConnectMessage, ConfigMessage, DetachMessage, DetachedMessage, ModelChangedMessage, ModelsMessage, ReadyMessage, ServedModelsMessage, SetModelMessage, ShutdownMessage } from "./connection";
import type { ActiveEditorMessage, FileResultsMessage, ListResourcesMessage, OpenEditorMessage, ResourcesMessage } from "./editor";
import type { JobCheckinMessage, JobCompleteMessage, JobProgressMessage } from "./jobs";
import type { CancelRunMessage, PanelCallMessage, CodeMapMessage, CodeMapRequestMessage, StateChangedMessage, PanelPromptMessage, PromptTextMessage, RevealRequestMessage, ListPanelMessage, ListSubagentsMessage, PanelReportMessage, ReadSubagentMessage, SubAgentMessage, SubAgentsListMessage } from "./panels";
import type { ApprovalMessage, ApprovalResponseMessage, BatchReviewAcceptFileMessage, BatchReviewAcceptMessage, BatchReviewRevertFileMessage, BatchReviewRevertMessage, BatchStatusMessage, CardAnsweredMessage, PromptExpiredMessage, UserQuestionMessage, UserQuestionResponseMessage } from "./prompts";
import type { ClearTodosMessage, CreateSessionMessage, DeleteSessionMessage, RenameSessionMessage, ReplayMessage, SessionLoadedMessage, SessionsListMessage, SwitchSessionMessage, TodoMessage, TranscriptMessage, TranscriptResyncMessage } from "./session";
import type { AgentModeMessage, ApprovalModeMessage, ContextModeMessage, EnforcementModeMessage, ListTogglesMessage, StreamingStateMessage, SubAgentLevelMessage, TemperatureMessage, ThinkingDepthMessage, ToggleNudgeMessage, ToggleServerMessage, ToggleSkillMessage, TogglesListMessage } from "./settings";
import type { DiffMessage, DivertToBackgroundMessage, FileProgressMessage, SubAgentEventMessage, ToolBackgroundedMessage, ToolCallMessage, ToolProgressMessage, ToolResultMessage, ToolTokensMessage, VerdictMessage } from "./tools";
import type { AgentStartingMessage, AnswerMessage, AssistantTextMessage, CommandMessage, CommandOutputMessage, ContextUsageMessage, ErrorMessage, NudgeInjectedMessage, OutputMessage, QueryMessage, QueuedMessage, RewindMessage, RewindPlanMessage, RewindPreviewMessage, RewoundMessage, NoticeMessage, SteerInjectedMessage, SteerMessage, StreamResetMessage, ThinkingEndMessage, ThinkingMessage, ThinkingStartMessage, TokenMessage, TurnIdleMessage } from "./turn";

export type ServerMessage =
  | ReadyMessage
  | OutputMessage
  | NoticeMessage
  | CommandOutputMessage
  | ApprovalMessage
  | AnswerMessage
  | TokenMessage
  | StreamResetMessage
  | TodoMessage
  | ThinkingMessage
  | ThinkingStartMessage
  | ThinkingEndMessage
  | ToolCallMessage
  | ToolResultMessage
  | ToolProgressMessage
  | ToolBackgroundedMessage
  | ToolTokensMessage
  | JobProgressMessage
  | VerdictMessage
  | SubAgentEventMessage
  | ErrorMessage
  | ConfigMessage
  | AutoConnectMessage
  | ModelsMessage
  | ServedModelsMessage
  | ModelChangedMessage
  | DiffMessage
  | SteerInjectedMessage
  | TurnIdleMessage
  | NudgeInjectedMessage
  | FileProgressMessage
  | BatchStatusMessage
  | SessionsListMessage
  | SubAgentsListMessage
  | SubAgentMessage
  | SubAgentLevelMessage
  | PanelReportMessage
  | CodeMapMessage
  | PromptTextMessage
  | StateChangedMessage
  | RevealRequestMessage
  | SessionLoadedMessage
  | ContextModeMessage
  | EnforcementModeMessage
  | ApprovalModeMessage
  | AgentModeMessage
  | ThinkingDepthMessage
  | TemperatureMessage
  | StreamingStateMessage
  | ContextUsageMessage
  | JobCompleteMessage
  | JobCheckinMessage
  | TogglesListMessage
  | ResourcesMessage
  | FileResultsMessage
  | ActiveEditorMessage
  | OpenEditorMessage
  | UserQuestionMessage
  | PromptExpiredMessage
  | CardAnsweredMessage
  | ReplayMessage
  | AssistantTextMessage
  | DetachedMessage
  | TranscriptResyncMessage
  | QueuedMessage
  | AgentStartingMessage
  | RewindPlanMessage
  | RewoundMessage;

export type ClientMessage =
  | QueryMessage
  | ListSubagentsMessage
  | ListPanelMessage
  | CodeMapRequestMessage
  | CancelRunMessage
  | PanelCallMessage
  | PanelPromptMessage
  | ReadSubagentMessage
  | ClearTodosMessage
  | TranscriptMessage
  | SteerMessage
  | DetachMessage
  | DivertToBackgroundMessage
  | ApprovalResponseMessage
  | UserQuestionResponseMessage
  | CommandMessage
  | CreateSessionMessage
  | SwitchSessionMessage
  | DeleteSessionMessage
  | RenameSessionMessage
  | BatchReviewAcceptMessage
  | BatchReviewRevertMessage
  | BatchReviewAcceptFileMessage
  | BatchReviewRevertFileMessage
  | ListTogglesMessage
  | ListResourcesMessage
  | ToggleServerMessage
  | ToggleSkillMessage
  | ToggleNudgeMessage
  | SetModelMessage
  | ShutdownMessage
  | RewindPreviewMessage
  | RewindMessage;
