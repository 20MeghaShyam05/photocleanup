/** Small shared pieces: toasts, modal, keyboard helper. */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import s from "./ui.module.css";

interface Toast {
  id: number;
  text: string;
  kind: "info" | "error";
}

const ToastContext = createContext<(text: string, kind?: Toast["kind"]) => void>(() => {});
export const useToast = () => useContext(ToastContext);

/** For errors that happen outside React, such as failed queries. */
export const toastBus = new EventTarget();

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const next = useRef(1);
  const show = useCallback((text: string, kind: Toast["kind"] = "info") => {
    const id = next.current++;
    setToasts((all) => [...all.filter((t) => t.text !== text), { id, text, kind }].slice(-4));
    window.setTimeout(
      () => setToasts((all) => all.filter((t) => t.id !== id)),
      kind === "error" ? 9000 : 4000,
    );
  }, []);
  useEffect(() => {
    const listen = (e: Event) => show((e as CustomEvent<string>).detail, "error");
    toastBus.addEventListener("error", listen);
    return () => toastBus.removeEventListener("error", listen);
  }, [show]);
  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className={s.toasts} aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={s.toast} data-kind={t.kind} role={t.kind === "error" ? "alert" : "status"}>
            <span dir="auto">{t.text}</span>
            <button
              className={s.close}
              aria-label="Dismiss"
              onClick={() => setToasts((all) => all.filter((x) => x.id !== t.id))}
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

const FOCUSABLE = 'button:not(:disabled), input:not(:disabled), select, textarea, a[href], [tabindex="0"]';

export function Modal(props: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const { onClose } = props;
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const target =
      box.current?.querySelector<HTMLElement>("[data-autofocus]") ??
      box.current?.querySelector<HTMLElement>(FOCUSABLE);
    (target ?? box.current)?.focus();
    return () => before?.focus?.();
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
      if (e.key === "Tab" && box.current) {
        const all = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
        const first = all[0];
        const last = all[all.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onClose]);
  return (
    <div className={s.backdrop} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={box}
        className={s.modal}
        data-wide={props.wide}
        role="dialog"
        aria-modal="true"
        aria-label={props.title}
        tabIndex={-1}
      >
        <h2>{props.title}</h2>
        {props.children}
      </div>
    </div>
  );
}

const TYPING = "input:not([type=checkbox]):not([type=range]):not([type=radio]), textarea, select";

/**
 * Page-wide shortcuts. Off while a dialog is open, while typing, and for browser shortcuts.
 * Enter and Space stay with a focused button, so keyboard users can still press it.
 */
export function useShortcuts(handlers: Record<string, (e: KeyboardEvent) => void>, active = true) {
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (e.defaultPrevented || e.altKey || document.querySelector('[role="dialog"]')) return;
      if (target.matches?.(TYPING)) return;
      const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      if ((key === "Enter" || key === " ") && target.closest?.("button, a, summary, input")) return;
      if (key.startsWith("Arrow") && target.matches?.("input[type=range], input[type=radio]")) return;
      const name = e.ctrlKey || e.metaKey ? `Mod+${key}` : key;
      const handler = latest.current[name];
      if (!handler) return;
      e.preventDefault();
      handler(e);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active]);
}

export function Banner({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warn" }) {
  return (
    <div className={s.banner} data-tone={tone} role="note">
      {children}
    </div>
  );
}

export function Bar({ value, label }: { value: number | null; label: string }) {
  const width = useMemo(() => `${Math.round((value ?? 0) * 100)}%`, [value]);
  return (
    <div
      className={s.bar}
      role="progressbar"
      aria-label={label}
      aria-valuenow={value === null ? undefined : Math.round(value * 100)}
      data-unknown={value === null}
    >
      <div style={value === null ? undefined : { inlineSize: width }} />
    </div>
  );
}
