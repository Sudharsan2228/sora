import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { ApprovalPanel } from "./components/island/ApprovalPanel";
import { CompletedPill } from "./components/island/CompactPill";
import { ConversationPanel } from "./components/island/ConversationPanel";
import { DynamicIsland } from "./components/island/DynamicIsland";
import { ErrorPanel, PresenceErrorPanel } from "./components/island/ErrorPanel";
import { ListeningPill } from "./components/island/ListeningPill";
import { ReadyPill } from "./components/island/ReadyPill";
import { SoraMark } from "./components/island/SoraMark";
import { TaskExecutionPanel } from "./components/island/TaskPanel";
import { resolveRuntimeConfig, SoraApi, SoraApiError, toTurnError } from "./lib/api";
import {
  applyRuntimeTheme,
  focusIslandWindow,
  ISLAND_HOTKEY_HINT,
  isTauriRuntime,
  listenTrayActions,
  registerGlobalIslandShortcut,
} from "./lib/desktop";
import {
  initialUiState,
  uiReducer,
  type UiAction,
} from "./lib/eventReducer";
import { SoraEventStream, type ConnectionStatus } from "./lib/eventStream";
import { makeClientMessageId } from "./lib/format";
import {
  INITIAL_PRESENCE,
  islandPresentation,
  isActivatable,
  isDismissable,
  parseApprovalDetail,
  parseTaskDetail,
  parseTurnError,
  presenceFromEventPayload,
  presenceFromWire,
  recoveryHint,
  type IslandPresentation,
} from "./lib/island";
import type {
  AgentState,
  ApprovalDecision,
  ConversationDetail,
  ConversationSummary,
  DeviceSelection,
  EventEnvelope,
  Health,
  ModeOverride,
  Presence,
  SystemInfo,
  VoiceProfile,
  VoiceSettings,
  VoiceStatus,
} from "./lib/types";
import { useIslandWindow } from "./lib/useIslandWindow";
import {
  initialVoiceUiState,
  isVoiceEventType,
  levelToBars,
  voiceReducer,
} from "./lib/voice";
import type { ConversationVoice } from "./components/island/ConversationPanel";

type BootState = "loading" | "error" | "ready";

function describeBootError(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "SORA Core could not be reached.";
}

/** Content family key so state changes inside a surface do not remount it. */
function contentKeyFor(presentation: IslandPresentation): string {
  if (presentation === "conversation") return "conversation";
  return presentation;
}

/** How long the desktop shell waits for the core it just spawned to boot. */
const MANAGED_CORE_WAIT_MS = 25_000;

/**
 * A managed core is started by the desktop shell in parallel with the webview,
 * so its first health check can race the Python process start. Wait for it
 * (bounded) only when the shell owns the process; browser preview fails fast.
 */
async function waitForCore(
  client: SoraApi,
  managed: boolean,
  cancelled: () => boolean,
): Promise<[Health, SystemInfo]> {
  const deadline = Date.now() + (managed ? MANAGED_CORE_WAIT_MS : 0);
  for (;;) {
    try {
      return await Promise.all([client.health(), client.systemInfo()]);
    } catch (error) {
      const unreachable = error instanceof SoraApiError && error.code === "CORE_UNREACHABLE";
      if (!managed || !unreachable || Date.now() >= deadline || cancelled()) throw error;
      await new Promise((resolve) => window.setTimeout(resolve, 400));
      if (cancelled()) throw error;
    }
  }
}

export default function App() {
  const [api, setApi] = useState<SoraApi | null>(null);
  const apiRef = useRef<SoraApi | null>(null);
  const [bootState, setBootState] = useState<BootState>("loading");
  const [bootError, setBootError] = useState("");
  const [bootNonce, setBootNonce] = useState(0);

  const [health, setHealth] = useState<Health | null>(null);
  const [maxChars, setMaxChars] = useState(8000);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const [connection, setConnection] = useState<ConnectionStatus>("connecting");
  const [ui, dispatch] = useReducer(uiReducer, initialUiState);
  const [voiceUi, dispatchVoice] = useReducer(voiceReducer, initialVoiceUiState);
  const [voiceSettingsOpen, setVoiceSettingsOpen] = useState(false);
  const [voicePending, setVoicePending] = useState(false);
  const voicePendingRef = useRef(false);
  const [voiceLoading, setVoiceLoading] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);

  const [presence, setPresence] = useState<Presence>(INITIAL_PRESENCE);
  const presenceRef = useRef<Presence>(INITIAL_PRESENCE);
  const [conversationExpanded, setConversationExpanded] = useState(false);

  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [modePending, setModePending] = useState(false);
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const [shellError, setShellError] = useState<string | null>(null);
  const [approvalPendingId, setApprovalPendingId] = useState<string | null>(null);
  const approvalPendingRef = useRef<string | null>(null);
  // Keyed by approval id so a refusal never leaks onto a later request.
  const [approvalFailure, setApprovalFailure] = useState<{
    approvalId: string;
    message: string;
  } | null>(null);

  const streamRef = useRef<SoraEventStream | null>(null);
  const switchingRef = useRef(false);
  const pendingEventsRef = useRef<EventEnvelope[]>([]);
  const selectionSeqRef = useRef(0);
  const islandRef = useRef<HTMLDivElement | null>(null);

  const presentation = islandPresentation(presence, bootState, conversationExpanded);
  useIslandWindow(islandRef, presentation);

  // Apply a presence snapshot, ignoring HTTP responses that are older than the
  // live state already received over the event socket.
  const adoptPresence = useCallback((next: Presence) => {
    const current = presenceRef.current;
    if (current.since && next.since && next.since < current.since) return;
    presenceRef.current = next;
    setPresence(next);
  }, []);

  const resetPresence = useCallback(() => {
    presenceRef.current = INITIAL_PRESENCE;
    setPresence(INITIAL_PRESENCE);
  }, []);

  const refreshConversations = useCallback(async () => {
    const client = apiRef.current;
    if (!client) return;
    try {
      const list = await client.listConversations();
      setConversations(list);
    } catch {
      // Listing is a convenience; a transient failure must not disrupt the turn.
    }
  }, []);

  const refreshHealth = useCallback(async () => {
    const client = apiRef.current;
    if (!client) return;
    try {
      const next = await client.health();
      setHealth(next);
    } catch {
      // Keep the last known health; the next poll may recover.
    }
  }, []);

  const handleStreamEvent = useCallback(
    (event: EventEnvelope) => {
      // Presence is global (it drives the island), so it is applied even while
      // the conversation view is mid-switch. Snapshot frames arrive after the
      // replay and always carry the authoritative current state.
      if (event.type === "agent.state") {
        const next = presenceFromEventPayload(event.payload, event.ts);
        if (next) adoptPresence(next);
        return;
      }
      // Voice events are global too: they drive the voice strip, the compact
      // listening pill, profile/settings state and error banners.
      if (isVoiceEventType(event.type)) {
        dispatchVoice({ type: "voice.event", event });
        const payload = event.payload ?? {};
        const finalTranscript =
          event.type === "voice.transcript" && payload.kind === "final";
        if (finalTranscript || event.type === "voice.session_stopped") {
          void refreshConversations();
        }
        return;
      }
      if (switchingRef.current) {
        pendingEventsRef.current.push(event);
        return;
      }
      dispatch({ type: "server.event", event });
      if (
        event.type === "assistant.completed" ||
        event.type === "turn.failed" ||
        event.type === "conversation.updated"
      ) {
        void refreshConversations();
      }
    },
    [adoptPresence, refreshConversations],
  );

  // Boot: resolve config, contact the local core, open (or create) a session,
  // then attach the replayable event stream from the snapshot's last sequence.
  // The stream asks for a presence snapshot so the island reflects real state.
  useEffect(() => {
    let cancelled = false;
    let stream: SoraEventStream | null = null;
    applyRuntimeTheme();

    async function boot() {
      setBootState("loading");
      setBootError("");
      resetPresence();
      dispatchVoice({ type: "voice.reset" });
      setVoiceError(null);
      try {
        const config = await resolveRuntimeConfig();
        if (config.startupError) {
          throw new Error(config.startupError);
        }
        if (!config.token) {
          throw new Error(
            "No API token is configured. Set VITE_SORA_API_TOKEN for browser development, or launch SORA through the desktop shell.",
          );
        }
        const client = new SoraApi(config);
        const [healthData, info] = await waitForCore(client, config.managed === true, () => cancelled);
        if (cancelled) return;

        // Native launches (including Windows startup) should leave the compact
        // ready island on the desktop rather than requiring a separate wake.
        if (isTauriRuntime()) {
          let startupPresence = presenceFromWire(await client.getPresence());
          if (isActivatable(startupPresence.state)) {
            startupPresence = presenceFromWire(await client.activatePresence());
          }
          adoptPresence(startupPresence);
        }

        let list = await client.listConversations();
        let active: ConversationDetail;
        if (list.length === 0) {
          const created = await client.createConversation();
          list = [created];
          active = { ...created, messages: [], last_event_seq: 0 };
        } else {
          active = await client.getConversation(list[0].id);
        }
        if (cancelled) return;

        // Phase 3 voice is optional: an older Core or a voice-disabled config
        // simply leaves the voice surfaces hidden instead of blocking boot.
        let voiceStatus: VoiceStatus | null = null;
        let voiceProfiles: VoiceProfile[] = [];
        try {
          [voiceStatus, voiceProfiles] = await Promise.all([
            client.voiceStatus(),
            client.voiceProfiles(),
          ]);
        } catch {
          voiceStatus = null;
          voiceProfiles = [];
        }
        if (cancelled) return;

        apiRef.current = client;
        setApi(client);
        setHealth(healthData);
        setMaxChars(info.max_user_message_chars);
        setConversations(list);
        if (voiceStatus) {
          dispatchVoice({ type: "voice.status", status: voiceStatus });
          dispatchVoice({ type: "voice.profiles", profiles: voiceProfiles });
        }
        activeIdRef.current = active.id;
        setActiveId(active.id);
        dispatch({ type: "conversation.loaded", detail: active });

        stream = new SoraEventStream(config.apiBaseUrl, config.token, active.last_event_seq, {
          onEvent: handleStreamEvent,
          onStatus: (status) => {
            if (!cancelled) setConnection(status);
          },
        });
        streamRef.current = stream;
        stream.connect();
        setBootState("ready");
      } catch (error) {
        if (cancelled) return;
        setBootError(describeBootError(error));
        setBootState("error");
      }
    }

    void boot();

    return () => {
      cancelled = true;
      stream?.disconnect();
      if (streamRef.current === stream) {
        streamRef.current = null;
      }
    };
  }, [adoptPresence, bootNonce, handleStreamEvent, resetPresence]);

  // Keep the model health indicator fresh while the app is open.
  useEffect(() => {
    if (!api) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .health()
        .then((next) => {
          if (!cancelled) setHealth(next);
        })
        .catch(() => {
          // Keep the last known health; the next poll may recover.
        });
    }, 20_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [api]);

  // -- island intents (keyboard, buttons, tray/global shortcut) --------------

  const activate = useCallback(async () => {
    const client = apiRef.current;
    if (!client || !isActivatable(presenceRef.current.state)) return;
    try {
      const out = await client.activatePresence();
      setConversationExpanded(false);
      adoptPresence(presenceFromWire(out));
      setShellError(null);
    } catch (error) {
      setShellError(toTurnError(error).message);
    }
  }, [adoptPresence]);

  const openConversation = useCallback(async () => {
    if (isActivatable(presenceRef.current.state)) {
      await activate();
    }
    if (presenceRef.current.state === "activated") {
      setConversationExpanded(true);
      void focusIslandWindow();
    }
  }, [activate]);

  const dismiss = useCallback(async () => {
    const client = apiRef.current;
    if (!client || !isDismissable(presenceRef.current.state)) return;
    try {
      const out = await client.dismissPresence();
      adoptPresence(presenceFromWire(out));
    } catch (error) {
      setShellError(toTurnError(error).message);
    }
  }, [adoptPresence]);

  // Dormant/completed/error → wake up; activated → hide; busy states only get
  // focused (the core ignores activation/dismissal while a turn is running).
  const handleHotkey = useCallback(() => {
    const state = presenceRef.current.state;
    if (isActivatable(state)) {
      void activate();
    } else if (state === "activated") {
      if (conversationExpanded) void dismiss();
      else setConversationExpanded(true);
    } else {
      void focusIslandWindow();
    }
  }, [activate, conversationExpanded, dismiss]);

  // Tray intents: Wake activates when idle (or just focuses a busy/ready
  // island); Hide minimizes only when the core allows dismissal.
  const handleWakeIntent = useCallback(() => {
    if (isActivatable(presenceRef.current.state)) {
      void activate();
    } else {
      void focusIslandWindow();
    }
  }, [activate]);

  const handleHideIntent = useCallback(() => {
    if (isDismissable(presenceRef.current.state)) {
      void dismiss();
    }
  }, [dismiss]);

  useEffect(() => {
    let cancelled = false;
    let cleanup: (() => void) | undefined;
    void listenTrayActions((action) => {
      if (action === "wake") handleWakeIntent();
      else handleHideIntent();
    }).then((fn) => {
      if (cancelled) fn();
      else cleanup = fn;
    });
    return () => {
      cancelled = true;
      cleanup?.();
    };
  }, [handleHideIntent, handleWakeIntent]);

  useEffect(() => {
    let cancelled = false;
    let cleanup: (() => void) | undefined;
    void registerGlobalIslandShortcut(handleHotkey).then((fn) => {
      if (cancelled) fn();
      else cleanup = fn;
    });

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (presenceRef.current.state === "activated" && conversationExpanded) {
          event.preventDefault();
          setConversationExpanded(false);
          return;
        }
        if (isDismissable(presenceRef.current.state)) {
          event.preventDefault();
          void dismiss();
        }
        return;
      }
      // In the desktop shell the global shortcut owns this combination;
      // handling the local key too would toggle the island twice.
      if (
        !isTauriRuntime() &&
        event.ctrlKey &&
        event.shiftKey &&
        !event.altKey &&
        (event.code === "Space" || event.key === " ")
      ) {
        event.preventDefault();
        handleHotkey();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      cancelled = true;
      cleanup?.();
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [conversationExpanded, dismiss, handleHotkey]);

  // -- conversation actions ---------------------------------------------------

  const selectConversation = useCallback(async (id: string) => {
    const client = apiRef.current;
    if (!client) return;
    if (id === activeIdRef.current) return;

    const seq = selectionSeqRef.current + 1;
    selectionSeqRef.current = seq;
    switchingRef.current = true;
    pendingEventsRef.current = [];

    try {
      const detail = await client.getConversation(id);
      if (seq !== selectionSeqRef.current) return;

      activeIdRef.current = id;
      setActiveId(id);
      dispatch({ type: "conversation.loaded", detail });

      const buffered = pendingEventsRef.current;
      pendingEventsRef.current = [];
      switchingRef.current = false;
      for (const event of buffered) {
        if (event.seq > detail.last_event_seq) {
          dispatch({ type: "server.event", event });
        }
      }
      setShellError(null);
    } catch (error) {
      if (seq !== selectionSeqRef.current) return;
      switchingRef.current = false;
      pendingEventsRef.current = [];
      setShellError(toTurnError(error).message);
    }
  }, []);

  const handleNewConversation = useCallback(async () => {
    const client = apiRef.current;
    if (!client || creatingRef.current) return;

    const current = conversations.find((item) => item.id === activeIdRef.current);
    if (current && current.title === "New session" && ui.messages.length === 0) {
      // Don't pile up identical empty sessions.
      return;
    }

    creatingRef.current = true;
    setCreating(true);
    try {
      const created = await client.createConversation();
      const detail: ConversationDetail = { ...created, messages: [], last_event_seq: 0 };
      setConversations((previous) => [created, ...previous.filter((item) => item.id !== created.id)]);
      activeIdRef.current = created.id;
      setActiveId(created.id);
      dispatch({ type: "conversation.loaded", detail });
      setShellError(null);
    } catch (error) {
      setShellError(toTurnError(error).message);
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  }, [conversations, ui.messages.length]);

  const handleModeChange = useCallback(
    async (value: ModeOverride) => {
      const client = apiRef.current;
      const conversationId = activeIdRef.current;
      if (!client || !conversationId || modePending) return;
      setModePending(true);
      try {
        const updated = await client.updateModeOverride(conversationId, value);
        setConversations((previous) =>
          previous.map((item) => (item.id === updated.id ? updated : item)),
        );
        setShellError(null);
      } catch (error) {
        setShellError(toTurnError(error).message);
      } finally {
        setModePending(false);
      }
    },
    [modePending],
  );

  const handleSend = useCallback(
    async (raw: string): Promise<boolean> => {
      const client = apiRef.current;
      const conversationId = activeIdRef.current;
      const content = raw.trim();
      if (!client || !conversationId || !content || sendingRef.current) return false;

      sendingRef.current = true;
      setSending(true);
      try {
        const accepted = await client.sendMessage(
          conversationId,
          content,
          makeClientMessageId(),
        );
        dispatch({ type: "message.accepted", userMessage: accepted.user_message, turnId: accepted.turn_id });
        setDraft("");
        setShellError(null);
        void refreshConversations();
        return true;
      } catch (error) {
        dispatch({ type: "send.failed", error: toTurnError(error) });
        return false;
      } finally {
        sendingRef.current = false;
        setSending(false);
      }
    },
    [refreshConversations],
  );

  const dismissBanner = useCallback(() => {
    dispatch({ type: "error.dismissed" } satisfies UiAction);
    setShellError(null);
  }, []);

  const handleApprovalDecision = useCallback(
    async (decision: ApprovalDecision) => {
      const client = apiRef.current;
      const approval = parseApprovalDetail(presenceRef.current.detail);
      if (!client || !approval?.id || approvalPendingRef.current) return;
      const approvalId = approval.id;
      approvalPendingRef.current = approvalId;
      setApprovalPendingId(approvalId);
      setApprovalFailure(null);
      const syncPresence = async () => {
        try {
          adoptPresence(presenceFromWire(await client.getPresence()));
        } catch {
          // Event delivery will still drive the island.
        }
      };
      try {
        await client.decideApproval(approvalId, decision);
        // The core records the decision and publishes the next presence state;
        // pull a snapshot too so the island never rests on a stale prompt.
        await syncPresence();
      } catch (error) {
        setApprovalFailure({ approvalId, message: toTurnError(error).message });
        // A refused decision often means the prompt is stale; resync so the
        // island can leave it if the core has already moved on.
        await syncPresence();
      } finally {
        approvalPendingRef.current = null;
        setApprovalPendingId(null);
      }
    },
    [adoptPresence],
  );

  // -- voice actions ----------------------------------------------------------

  const syncPresenceFromCore = useCallback(async () => {
    const client = apiRef.current;
    if (!client) return;
    try {
      adoptPresence(presenceFromWire(await client.getPresence()));
    } catch {
      // Event delivery still drives presence.
    }
  }, [adoptPresence]);

  const loadVoice = useCallback(async (includeDevices = false) => {
    const client = apiRef.current;
    if (!client) return;
    setVoiceLoading(true);
    try {
      const [status, profiles] = await Promise.all([client.voiceStatus(), client.voiceProfiles()]);
      dispatchVoice({ type: "voice.status", status });
      dispatchVoice({ type: "voice.profiles", profiles });
      setVoiceError(null);
      if (includeDevices && status.enabled) {
        try {
          const devices = await client.voiceDevices();
          dispatchVoice({ type: "voice.devices", devices });
        } catch (error) {
          setVoiceError(toTurnError(error).message);
        }
      }
    } catch (error) {
      setVoiceError(toTurnError(error).message);
    } finally {
      setVoiceLoading(false);
    }
  }, []);

  const voiceSessionActive = voiceUi.status?.session.active ?? false;

  const handleToggleVoiceSession = useCallback(async () => {
    const client = apiRef.current;
    if (!client || voicePendingRef.current) return;
    voicePendingRef.current = true;
    setVoicePending(true);
    try {
      const status = voiceSessionActive
        ? await client.stopVoiceSession()
        : await client.startVoiceSession(activeIdRef.current);
      dispatchVoice({ type: "voice.status", status });
      setVoiceError(null);
      await syncPresenceFromCore();
    } catch (error) {
      setVoiceError(toTurnError(error).message);
      // A failed start (worker unavailable) or stop still leaves a real state
      // on the server; resync so the strip never claims a session it lost.
      try {
        const status = await client.voiceStatus();
        dispatchVoice({ type: "voice.status", status });
      } catch {
        // Keep the last known state.
      }
    } finally {
      voicePendingRef.current = false;
      setVoicePending(false);
    }
  }, [syncPresenceFromCore, voiceSessionActive]);

  const handleInterruptVoice = useCallback(async () => {
    const client = apiRef.current;
    if (!client || voicePendingRef.current) return;
    voicePendingRef.current = true;
    setVoicePending(true);
    try {
      await client.interruptVoice();
      const status = await client.voiceStatus();
      dispatchVoice({ type: "voice.status", status });
      setVoiceError(null);
      await syncPresenceFromCore();
    } catch (error) {
      setVoiceError(toTurnError(error).message);
    } finally {
      voicePendingRef.current = false;
      setVoicePending(false);
    }
  }, [syncPresenceFromCore]);

  const handleToggleVoiceSettings = useCallback(() => {
    const next = !voiceSettingsOpen;
    setVoiceSettingsOpen(next);
    if (next) void loadVoice(true);
  }, [loadVoice, voiceSettingsOpen]);

  const handleRefreshVoice = useCallback(() => {
    void loadVoice(true);
  }, [loadVoice]);

  const handleUpdateVoiceSettings = useCallback(
    async (patch: Partial<VoiceSettings>) => {
      const client = apiRef.current;
      if (!client || voicePendingRef.current) return;
      voicePendingRef.current = true;
      setVoicePending(true);
      try {
        const result = await client.updateVoiceSettings(patch);
        dispatchVoice({ type: "voice.settings", settings: result.settings });
        setVoiceError(null);
      } catch (error) {
        setVoiceError(toTurnError(error).message);
      } finally {
        voicePendingRef.current = false;
        setVoicePending(false);
      }
    },
    [],
  );

  const handleActivateProfile = useCallback(async (profileId: string) => {
    const client = apiRef.current;
    if (!client || voicePendingRef.current) return;
    voicePendingRef.current = true;
    setVoicePending(true);
    try {
      const profile = await client.activateVoiceProfile(profileId);
      dispatchVoice({ type: "voice.profile", profile });
      const status = await client.voiceStatus();
      dispatchVoice({ type: "voice.status", status });
      setVoiceError(null);
    } catch (error) {
      setVoiceError(toTurnError(error).message);
    } finally {
      voicePendingRef.current = false;
      setVoicePending(false);
    }
  }, []);

  const handleDeactivateProfile = useCallback(async () => {
    const client = apiRef.current;
    if (!client || voicePendingRef.current) return;
    voicePendingRef.current = true;
    setVoicePending(true);
    try {
      const status = await client.deactivateVoiceProfile();
      dispatchVoice({ type: "voice.status", status });
      setVoiceError(null);
    } catch (error) {
      setVoiceError(toTurnError(error).message);
    } finally {
      voicePendingRef.current = false;
      setVoicePending(false);
    }
  }, []);

  const handleSelectVoiceDevice = useCallback(async (selection: DeviceSelection) => {
    const client = apiRef.current;
    if (!client || voicePendingRef.current) return;
    voicePendingRef.current = true;
    setVoicePending(true);
    try {
      const result = await client.selectVoiceDevices(selection);
      dispatchVoice({ type: "voice.settings", settings: result.settings });
      setVoiceError(null);
    } catch (error) {
      setVoiceError(toTurnError(error).message);
    } finally {
      voicePendingRef.current = false;
      setVoicePending(false);
    }
  }, []);

  // -- render -----------------------------------------------------------------

  const activeSummary = conversations.find((item) => item.id === activeId) ?? null;
  const activeOverride: ModeOverride = activeSummary?.mode_override ?? "auto";
  const bannerText = ui.lastError ? ui.lastError.message : shellError;
  const voiceStatus = voiceUi.status;
  const voiceLevelBars =
    voiceStatus && voiceStatus.audio_level.level > 0.01 ?
       levelToBars(voiceStatus.audio_level.level, 7)
      : [];
  const voiceInputLevels = voiceStatus?.audio_level.source === "input" ? voiceLevelBars : [];
  const voiceProps: ConversationVoice | undefined =
    voiceStatus ?
       {
        status: voiceStatus,
        levelBars: voiceLevelBars,
        settingsOpen: voiceSettingsOpen,
        profiles: voiceUi.profiles,
        devices: voiceUi.devices,
        loading: voiceLoading,
        pending: voicePending,
        error: voiceError,
        onToggleSession: () => void handleToggleVoiceSession(),
        onInterrupt: () => void handleInterruptVoice(),
        onToggleSettings: handleToggleVoiceSettings,
        onRefreshVoice: handleRefreshVoice,
        onUpdateSettings: (patch) => void handleUpdateVoiceSettings(patch),
        onActivateProfile: (profileId) => void handleActivateProfile(profileId),
        onDeactivateProfile: () => void handleDeactivateProfile(),
        onSelectDevice: (selection) => void handleSelectVoiceDevice(selection),
      }
    : undefined;

  let content: React.ReactNode = null;
  switch (presentation) {
    case "boot":
      content = (
        <div
          className="compact-pill boot-pill"
          data-testid="boot-pill"
          data-island-drag
          role="status"
        >
          <SoraMark state="boot" size="sm" />
          <span className="compact-pill__copy">
            <span className="compact-pill__title">Starting SORA</span>
            <span className="compact-pill__sub">Contacting the local core…</span>
          </span>
          <span className="boot-pill__bar" aria-hidden="true">
            <i />
          </span>
        </div>
      );
      break;

    case "boot-error":
      content = (
        <ErrorPanel
          testId="boot-error-panel"
          title="SORA Core is unavailable"
          message={bootError}
          hint={`Make sure the local SORA core is running, then retry. Press ${ISLAND_HOTKEY_HINT} any time to wake SORA.`}
          actionLabel="Retry connection"
          onAction={() => setBootNonce((value) => value + 1)}
        />
      );
      break;

    case "listening":
      content = (
        <ListeningPill
          state={voiceStatus?.state === "transcribing" ? "transcribing" : "listening"}
          partial={voiceStatus?.partial_transcript}
          levels={voiceInputLevels.length > 0 ? voiceInputLevels : undefined}
          interrupted={voiceStatus?.state === "interrupted"}
          onStop={
            voiceStatus?.session.active ? () => void handleToggleVoiceSession() : undefined
          }
        />
      );
      break;

    case "pill":
      content = <CompletedPill onOpen={() => void openConversation()} />;
      break;

    case "compact":
      content = (
        <ReadyPill
          onOpen={() => {
            setConversationExpanded(true);
            void focusIslandWindow();
          }}
        />
      );
      break;

    case "error": {
      const error = parseTurnError(presence.detail.error);
      content = (
        <PresenceErrorPanel
          error={error}
          hint={recoveryHint(error, health?.model.runtime_reachable ?? null)}
          onOpenConversation={() => void openConversation()}
          onDismiss={() => void dismiss()}
        />
      );
      break;
    }

    case "task":
      content = <TaskExecutionPanel task={parseTaskDetail(presence.detail)} api={api} />;
      break;

    case "approval": {
      const approval = parseApprovalDetail(presence.detail);
      const approvalId = approval?.id ?? null;
      content = (
        <ApprovalPanel
          approval={approval}
          actionsEnabled={approvalId !== null}
          pending={approvalId !== null && approvalPendingId === approvalId}
          error={
            approvalId !== null && approvalFailure?.approvalId === approvalId ?
               approvalFailure.message
              : null
          }
          onApprove={() => void handleApprovalDecision("approved")}
          onReject={() => void handleApprovalDecision("rejected")}
        />
      );
      break;
    }

    case "conversation": {
      const conversationState =
        presence.state === "thinking" || presence.state === "speaking" ?
           presence.state
          : "activated";
      content = (
        <ConversationPanel
          api={api}
          state={conversationState}
          connection={connection}
          health={health}
          messages={ui.messages}
          phase={ui.phase}
          streamRoute={ui.streamRoute}
          streamMode={ui.streamMode}
          streamContent={ui.streamContent}
          maxChars={maxChars}
          draft={draft}
          sending={sending}
          bannerText={bannerText}
          activeSummary={activeSummary}
          activeOverride={activeOverride}
          modePending={modePending}
          conversations={conversations}
          activeId={activeId}
          creating={creating}
          voice={voiceProps}
          onDraftChange={setDraft}
          onSubmit={handleSend}
          onModeChange={(value) => void handleModeChange(value)}
          onSelectConversation={(id) => void selectConversation(id)}
          onNewConversation={() => void handleNewConversation()}
          onDismiss={() => void dismiss()}
          onDismissBanner={dismissBanner}
          onRefreshHealth={() => void refreshHealth()}
        />
      );
      break;
    }

    case "hidden":
    default:
      content = null;
  }

  const agentState: AgentState | null = bootState === "ready" ? presence.state : null;

  return (
    <DynamicIsland
      ref={islandRef}
      presentation={presentation}
      agentState={agentState}
      contentKey={contentKeyFor(presentation)}
    >
      {content}
    </DynamicIsland>
  );
}
