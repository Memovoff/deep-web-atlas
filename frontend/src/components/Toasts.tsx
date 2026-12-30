import { CircleCheck, Info, TriangleAlert, X } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';

export function Toasts() {
  const { toasts, dismissToast } = useAtlas();
  if (!toasts.length) return null;
  return (
    <div className="toasts" aria-live="polite" aria-relevant="additions">
      {toasts.map((toast) => (
        <div
          key={toast.id}
          className={`toast toast--${toast.tone}`}
          role={toast.tone === 'error' ? 'alert' : 'status'}
        >
          <span className="toast__icon" aria-hidden="true">
            {toast.tone === 'success' ? (
              <CircleCheck size={16} />
            ) : toast.tone === 'error' ? (
              <TriangleAlert size={16} />
            ) : (
              <Info size={16} />
            )}
          </span>
          <p className="toast__text">{toast.message}</p>
          <button
            type="button"
            className="toast__close"
            onClick={() => dismissToast(toast.id)}
            aria-label="Закрыть уведомление"
            title="Закрыть"
          >
            <X size={13} aria-hidden="true" />
          </button>
        </div>
      ))}
    </div>
  );
}
