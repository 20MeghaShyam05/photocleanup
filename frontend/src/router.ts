import { useSyncExternalStore } from "react";

export const TABS = ["similar", "near", "exact", "blurry", "problems"] as const;
export type Tab = (typeof TABS)[number];

export type Route =
  | { page: "home" }
  | { page: "progress" | "summary"; scan: number }
  | { page: "review"; scan: number; tab: Tab | null }
  | { page: "history" }
  | { page: "settings" };

export function parse(hash: string): Route {
  const [first, id, page, tab] = hash.replace(/^#?\/?/, "").split("/");
  if (first === "history" || first === "settings") return { page: first };
  const scan = Number(id);
  if (first === "scan" && Number.isInteger(scan) && scan > 0) {
    if (page === "progress") return { page, scan };
    if (page === "review") {
      return { page, scan, tab: TABS.find((t) => t === tab) ?? null };
    }
    return { page: "summary", scan };
  }
  return { page: "home" };
}

function subscribe(notify: () => void) {
  window.addEventListener("hashchange", notify);
  return () => window.removeEventListener("hashchange", notify);
}

export const useRoute = (): Route =>
  parse(useSyncExternalStore(subscribe, () => window.location.hash));

export function go(path: string, replace = false) {
  if (replace) window.location.replace(`#${path}`);
  else window.location.hash = path;
}
