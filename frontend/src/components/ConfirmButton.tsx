import { useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';

interface ConfirmButtonProps {
  /** Accessible name / tooltip for the icon trigger. */
  title: string;
  onConfirm: () => Promise<void> | void;
  confirmLabel?: string;
  className?: string;
  iconSize?: number;
  disabled?: boolean;
}

/**
 * Two-step destructive action: first click arms it, explicit confirmation runs it.
 * Disarms automatically after a few seconds so it never lingers.
 */
export function ConfirmButton({
  title,
  onConfirm,
  confirmLabel = 'Удалить',
  className = 'iconbtn iconbtn--sm iconbtn--danger',
  iconSize = 14,
  disabled = false,
}: ConfirmButtonProps) {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!armed) return undefined;
    const timer = window.setTimeout(() => setArmed(false), 5000);
    return () => window.clearTimeout(timer);
  }, [armed]);

  if (!armed) {
    return (
      <button
        type="button"
        className={className}
        onClick={() => setArmed(true)}
        aria-label={title}
        title={title}
        disabled={disabled}
      >
        <Trash2 size={iconSize} aria-hidden="true" />
      </button>
    );
  }

  return (
    <span className="confirm" role="group" aria-label={title}>
      <button
        type="button"
        className="btn btn--sm btn--danger"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            await onConfirm();
          } finally {
            setBusy(false);
            setArmed(false);
          }
        }}
      >
        {busy ? '…' : confirmLabel}
      </button>
      <button
        type="button"
        className="btn btn--sm"
        disabled={busy}
        onClick={() => setArmed(false)}
      >
        Нет
      </button>
    </span>
  );
}
