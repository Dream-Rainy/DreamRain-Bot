export interface BotStatusEvent {
  bot_online: boolean;
}

export interface SnapshotEvent {
  modules: string[];
  resource_keys: string[];
}

export interface PermissionsEvent {
  subject_uuid?: string | null;
}

type EventMap = {
  bot_status: BotStatusEvent;
  snapshot: SnapshotEvent;
  permissions: PermissionsEvent;
};

type Listener<K extends keyof EventMap> = (payload: EventMap[K]) => void;

const listeners: { [K in keyof EventMap]: Set<Listener<K>> } = {
  bot_status: new Set(),
  snapshot: new Set(),
  permissions: new Set(),
};

let source: EventSource | null = null;

function dispatch<K extends keyof EventMap>(type: K, raw: string): void {
  try {
    const parsed = JSON.parse(raw) as EventMap[K];
    for (const fn of Array.from(listeners[type])) {
      try {
        fn(parsed);
      } catch {
        // Ignore individual listener errors.
      }
    }
  } catch {
    // Ignore malformed SSE payload.
  }
}

export function startEventStream(): void {
  if (typeof EventSource === "undefined" || source !== null) {
    return;
  }
  const es = new EventSource("/manage/api/events/stream", { withCredentials: true });
  es.addEventListener("bot_status", (ev) => dispatch("bot_status", (ev as MessageEvent).data));
  es.addEventListener("snapshot", (ev) => dispatch("snapshot", (ev as MessageEvent).data));
  es.addEventListener("permissions", (ev) => dispatch("permissions", (ev as MessageEvent).data));
  source = es;
}

export function stopEventStream(): void {
  if (source !== null) {
    source.close();
    source = null;
  }
}

export function onManagementEvent<K extends keyof EventMap>(
  type: K,
  listener: Listener<K>,
): () => void {
  listeners[type].add(listener);
  return () => {
    listeners[type].delete(listener);
  };
}
