import { useEffect, useRef } from "react";
import { Icon } from "./Icon";

const SHORTCUTS = [
  [["Space", "K"], "Play or pause"],
  [["←", "→"], "Previous or next frame"],
  [["Shift", "← / →"], "Seek one second"],
  [["J", "L"], "Seek five seconds"],
  [["[", "]"], "Decrease or increase speed"],
  [["1"], "Reset to 1× speed"],
  [["Home", "End"], "First or last frame"],
  [["Page ↑", "Page ↓"], "Previous or next episode"],
  [["F"], "Fullscreen camera grid"],
  [["?"], "Show this shortcut sheet"],
] as const;

export function HelpDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const closeButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    closeButton.current?.focus();
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [onClose, open]);

  if (!open) return null;
  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        className="help-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="shortcut-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header>
          <div>
            <p className="eyebrow">Reference</p>
            <h2 id="shortcut-title">Keyboard shortcuts</h2>
          </div>
          <button ref={closeButton} type="button" className="icon-button" onClick={onClose} aria-label="Close shortcuts">
            <Icon name="x" />
          </button>
        </header>
        <div className="shortcut-list">
          {SHORTCUTS.map(([keys, label]) => (
            <div className="shortcut-row" key={label}>
              <span className="shortcut-keys">
                {keys.map((key) => <kbd key={key}>{key}</kbd>)}
              </span>
              <span>{label}</span>
            </div>
          ))}
        </div>
        <footer>Shortcuts are disabled while typing in a field.</footer>
      </section>
    </div>
  );
}
