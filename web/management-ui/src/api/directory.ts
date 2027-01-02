import { useEffect, useState } from "react";
import { apiRequest } from "./client";
import { onManagementEvent } from "./events";

export interface NameDirectory {
  groups: Record<string, string>;
  users: Record<string, string>;
}

let currentDirectory: NameDirectory = { groups: {}, users: {} };
let loadedOnce = false;
let inflight: Promise<NameDirectory> | null = null;
const subscribers = new Set<(dir: NameDirectory) => void>();

function notifyAll(next: NameDirectory): void {
  currentDirectory = next;
  for (const fn of Array.from(subscribers)) {
    try {
      fn(next);
    } catch {
      // Ignore individual subscriber errors.
    }
  }
}

export async function refreshDirectory(): Promise<NameDirectory> {
  if (inflight) return inflight;
  inflight = apiRequest<NameDirectory>("directory", undefined, { silentAuth: true })
    .then((data) => {
      loadedOnce = true;
      const normalized: NameDirectory = {
        groups: data && typeof data.groups === "object" && data.groups ? data.groups : {},
        users: data && typeof data.users === "object" && data.users ? data.users : {},
      };
      notifyAll(normalized);
      return normalized;
    })
    .catch(() => currentDirectory)
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

export function isPlaceholderGroupName(name?: string | null, rawId?: string | null): boolean {
  const clean = String(name || "").trim();
  if (!clean) return true;
  if (rawId && clean === String(rawId).trim()) return true;
  return clean.startsWith("QQ 群 ") || clean.startsWith("官方群 ");
}

export function lookupName(
  table: Record<string, string>,
  ...keys: Array<string | number | null | undefined>
): string {
  for (const raw of keys) {
    if (raw === null || raw === undefined) continue;
    const key = String(raw).trim();
    if (!key) continue;
    const found = table[key];
    if (found && found.trim()) return found.trim();
  }
  return "";
}

export function useDirectory() {
  const [dir, setDir] = useState<NameDirectory>(currentDirectory);

  useEffect(() => {
    subscribers.add(setDir);
    if (!loadedOnce) {
      refreshDirectory();
    } else {
      setDir(currentDirectory);
    }
    const offSnap = onManagementEvent("snapshot", (ev) => {
      if (
        ev.modules.includes("permissions") ||
        ev.modules.includes("clanbattle") ||
        ev.modules.includes("tournament")
      ) {
        refreshDirectory();
      }
    });
    const offPerms = onManagementEvent("permissions", () => {
      refreshDirectory();
    });
    return () => {
      subscribers.delete(setDir);
      offSnap();
      offPerms();
    };
  }, []);

  return {
    groups: dir.groups,
    users: dir.users,
    groupName: (...keys: Array<string | number | null | undefined>) =>
      lookupName(dir.groups, ...keys),
    userName: (...keys: Array<string | number | null | undefined>) =>
      lookupName(dir.users, ...keys),
  };
}
