import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AlertCircle, KeyRound, LoaderCircle, LogOut, ShieldOff, X } from 'lucide-react';
import { ApiError } from '../api/client';
import { useAtlas } from '../state/AtlasContext';

const ROLE_LABELS: Record<string, string> = {
  owner: 'Владелец',
  admin: 'Администратор',
  member: 'Участник',
  viewer: 'Наблюдатель',
};

export function AccountDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { user, changePassword, logout, logoutAll, workspaceRole } = useAtlas();
  const panelRef = useRef<HTMLDivElement>(null);
  const previousFocus = useRef<Element | null>(null);
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [logoutAction, setLogoutAction] = useState<'current' | 'all' | null>(null);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const [failedLogoutAction, setFailedLogoutAction] = useState<'current' | 'all' | null>(null);
  const logoutPendingRef = useRef(false);

  useEffect(() => {
    if (!open) return undefined;
    previousFocus.current = document.activeElement;
    setCurrentPassword('');
    setNewPassword('');
    setError(null);
    setSuccess(null);
    setLogoutAction(null);
    setLogoutError(null);
    setFailedLogoutAction(null);
    logoutPendingRef.current = false;
    panelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        if (!logoutPendingRef.current) onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const panel = panelRef.current;
      if (!panel) return;
      const focusable = Array.from(
        panel.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
      if (focusable.length === 0) {
        event.preventDefault();
        panel.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (!panel.contains(active)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      } else if (event.shiftKey && (active === first || active === panel)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      const previous = previousFocus.current;
      if (previous instanceof HTMLElement && document.contains(previous)) previous.focus();
    };
  }, [open, onClose]);

  if (!open || !user) return null;

  const submitPassword = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (changing) return;
    if (!currentPassword || newPassword.length < 10) {
      setError('Укажите текущий пароль и новый пароль длиной не менее 10 символов.');
      return;
    }
    setChanging(true);
    setError(null);
    setSuccess(null);
    try {
      await changePassword({ current_password: currentPassword, new_password: newPassword });
      setCurrentPassword('');
      setNewPassword('');
      setSuccess('Пароль изменён. Остальные сессии завершены.');
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error && caught.message
            ? caught.message
            : 'Не удалось изменить пароль.',
      );
    } finally {
      setChanging(false);
    }
  };

  const performLogout = async (scope: 'current' | 'all') => {
    if (logoutPendingRef.current) return;
    logoutPendingRef.current = true;
    setLogoutAction(scope);
    setLogoutError(null);
    setFailedLogoutAction(null);
    try {
      const result = await (scope === 'all' ? logoutAll() : logout());
      if (result.status === 'failed') {
        setLogoutError(
          result.message ?? 'Не удалось подтвердить выход на сервере. Сессия не отозвана.',
        );
        setFailedLogoutAction(scope);
      }
    } catch {
      setLogoutError(
        scope === 'all'
          ? 'Выход на всех устройствах не подтверждён: сессии на сервере могут оставаться активными. Повторите попытку.'
          : 'Выход не подтверждён: сессия на сервере может оставаться активной. Повторите попытку.',
      );
      setFailedLogoutAction(scope);
    } finally {
      logoutPendingRef.current = false;
      setLogoutAction(null);
    }
  };

  return (
    <div
      className="modal"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !logoutPendingRef.current) onClose();
      }}
    >
      <div
        className="modal__panel account-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="account-dialog-title"
        tabIndex={-1}
        ref={panelRef}
      >
        <div className="modal__head">
          <div>
            <p className="eyebrow">Профиль</p>
            <h2 className="modal__title" id="account-dialog-title">
              {user.display_name}
            </h2>
          </div>
          <button
            type="button"
            className="iconbtn"
            onClick={onClose}
            aria-label="Закрыть профиль"
            disabled={logoutAction !== null}
          >
            <X size={17} aria-hidden="true" />
          </button>
        </div>
        <div className="modal__body stack stack--sm">
          <dl className="fact-grid">
            <div className="fact">
              <dt>Email</dt>
              <dd>{user.email}</dd>
            </div>
            {workspaceRole && (
              <div className="fact">
                <dt>Роль в исследовании</dt>
                <dd>{ROLE_LABELS[workspaceRole] ?? workspaceRole}</dd>
              </div>
            )}
          </dl>

          <section className="panel-section" aria-labelledby="change-password-title">
            <h3 className="section-title" id="change-password-title">
              Смена пароля
            </h3>
            {error && (
              <p className="form-error" role="alert">
                <AlertCircle size={15} aria-hidden="true" />
                <span>{error}</span>
              </p>
            )}
            {success && (
              <p className="notice" role="status">
                {success}
              </p>
            )}
            <form className="stack stack--sm" onSubmit={submitPassword} noValidate>
              <div className="field">
                <label htmlFor="account-current-password">Текущий пароль</label>
                <input
                  id="account-current-password"
                  className="input"
                  type="password"
                  autoComplete="current-password"
                  maxLength={128}
                  value={currentPassword}
                  onChange={(event) => setCurrentPassword(event.target.value)}
                  disabled={changing}
                />
              </div>
              <div className="field">
                <label htmlFor="account-new-password">Новый пароль</label>
                <input
                  id="account-new-password"
                  className="input"
                  type="password"
                  autoComplete="new-password"
                  minLength={10}
                  maxLength={128}
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  disabled={changing}
                />
              </div>
              <button type="submit" className="btn btn--primary btn--sm" disabled={changing}>
                {changing ? (
                  <LoaderCircle size={14} className="spin" aria-hidden="true" />
                ) : (
                  <KeyRound size={14} aria-hidden="true" />
                )}
                Изменить пароль
              </button>
            </form>
          </section>

          {logoutError && (
            <p className="form-error" role="alert">
              <AlertCircle size={15} aria-hidden="true" />
              <span>{logoutError}</span>
            </p>
          )}
          <div className="btn-row account-dialog__actions">
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => void performLogout('current')}
              disabled={logoutAction !== null}
              aria-busy={logoutAction === 'current'}
            >
              {logoutAction === 'current' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <LogOut size={14} aria-hidden="true" />
              )}
              {logoutAction === 'current'
                ? 'Выходим…'
                : failedLogoutAction === 'current'
                  ? 'Повторить выход'
                  : 'Выйти'}
            </button>
            <button
              type="button"
              className="btn btn--sm btn--danger"
              onClick={() => void performLogout('all')}
              disabled={logoutAction !== null}
              aria-busy={logoutAction === 'all'}
            >
              {logoutAction === 'all' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <ShieldOff size={14} aria-hidden="true" />
              )}
              {logoutAction === 'all'
                ? 'Завершаем сессии…'
                : failedLogoutAction === 'all'
                  ? 'Повторить выход на всех устройствах'
                  : 'Выйти на всех устройствах'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
