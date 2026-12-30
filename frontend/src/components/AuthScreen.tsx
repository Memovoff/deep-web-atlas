import { useState, type FormEvent } from 'react';
import { AlertCircle, LoaderCircle, LogIn, Moon, Sun, UserPlus } from 'lucide-react';
import { ApiError } from '../api/client';
import { useAtlas } from '../state/AtlasContext';
import { BrandMark } from './BrandMark';

type AuthMode = 'login' | 'register';

export function AuthScreen() {
  const {
    login,
    registerUser,
    authNotice,
    clearAuthNotice,
    registrationEnabled,
    theme,
    toggleTheme,
  } = useAtlas();
  const [mode, setMode] = useState<AuthMode>('login');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const switchMode = (next: AuthMode) => {
    if (next === mode) return;
    setMode(next);
    setError(null);
    clearAuthNotice();
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const cleanEmail = email.trim();
    if (!cleanEmail || !password) {
      setError('Укажите email и пароль.');
      return;
    }
    if (mode === 'register') {
      if (!displayName.trim()) {
        setError('Укажите отображаемое имя.');
        return;
      }
      if (password.length < 10) {
        setError('Пароль должен содержать не менее 10 символов.');
        return;
      }
    }
    setSubmitting(true);
    setError(null);
    clearAuthNotice();
    try {
      if (mode === 'login') {
        await login({ email: cleanEmail, password });
      } else {
        await registerUser({
          email: cleanEmail,
          display_name: displayName.trim(),
          password,
        });
      }
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error && caught.message
            ? caught.message
            : 'Не удалось выполнить вход. Попробуйте ещё раз.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-shell">
      <main className="auth-card" aria-labelledby="auth-title">
        <div className="auth-card__head">
          <div className="auth-brand">
            <BrandMark size={42} />
            <div>
              <p className="eyebrow">DEEP WEB ATLAS</p>
              <h1 className="auth-title" id="auth-title">
                {mode === 'login' ? 'Вход в атлас' : 'Новый аккаунт'}
              </h1>
            </div>
          </div>
          <button
            type="button"
            className="iconbtn"
            onClick={toggleTheme}
            aria-label={theme === 'day' ? 'Включить ночную съёмку' : 'Включить дневной свет'}
            title={theme === 'day' ? 'Ночная съёмка' : 'Дневной свет'}
          >
            {theme === 'day' ? <Moon size={17} aria-hidden="true" /> : <Sun size={17} aria-hidden="true" />}
          </button>
        </div>

        <p className="auth-lead">
          Локальный исследовательский атлас публичного веба. Исследования, заметки и связи доступны
          только участникам соответствующего рабочего пространства.
        </p>

        {registrationEnabled && (
          <div className="auth-tabs" role="group" aria-label="Режим входа">
            <button
              type="button"
              className={`auth-tab ${mode === 'login' ? 'is-active' : ''}`}
              aria-pressed={mode === 'login'}
              onClick={() => switchMode('login')}
            >
              <LogIn size={15} aria-hidden="true" />
              Вход
            </button>
            <button
              type="button"
              className={`auth-tab ${mode === 'register' ? 'is-active' : ''}`}
              aria-pressed={mode === 'register'}
              onClick={() => switchMode('register')}
            >
              <UserPlus size={15} aria-hidden="true" />
              Регистрация
            </button>
          </div>
        )}

        {authNotice && (
          <p className="notice auth-notice" role="status">
            {authNotice}
          </p>
        )}
        {error && (
          <p className="form-error auth-error" role="alert">
            <AlertCircle size={15} aria-hidden="true" />
            <span>{error}</span>
          </p>
        )}

        <form className="stack stack--sm auth-form" onSubmit={submit} noValidate>
          <div className="field">
            <label htmlFor="auth-email">Email</label>
            <input
              id="auth-email"
              className="input"
              type="email"
              name="email"
              autoComplete="username"
              inputMode="email"
              maxLength={320}
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={submitting}
            />
          </div>
          {mode === 'register' && (
            <div className="field">
              <label htmlFor="auth-display-name">Отображаемое имя</label>
              <input
                id="auth-display-name"
                className="input"
                type="text"
                name="name"
                autoComplete="name"
                maxLength={120}
                required
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
                disabled={submitting}
              />
            </div>
          )}
          <div className="field">
            <label htmlFor="auth-password">Пароль</label>
            <input
              id="auth-password"
              className="input"
              type="password"
              name="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              minLength={mode === 'register' ? 10 : 1}
              maxLength={128}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={submitting}
              aria-describedby={mode === 'register' ? 'auth-password-hint' : undefined}
            />
            {mode === 'register' && (
              <p className="hint" id="auth-password-hint">
                Не менее 10 символов. Хранится только Argon2id-хеш.
              </p>
            )}
          </div>
          <button type="submit" className="btn btn--primary auth-submit" disabled={submitting}>
            {submitting ? (
              <LoaderCircle size={15} className="spin" aria-hidden="true" />
            ) : mode === 'login' ? (
              <LogIn size={15} aria-hidden="true" />
            ) : (
              <UserPlus size={15} aria-hidden="true" />
            )}
            {submitting
              ? 'Проверяем…'
              : mode === 'login'
                ? 'Войти'
                : 'Создать аккаунт'}
          </button>
        </form>

        {!registrationEnabled && mode === 'register' && (
          <p className="hint">Регистрация новых аккаунтов отключена администратором сервера.</p>
        )}
        <p className="auth-foot">
          {mode === 'login'
            ? 'Первый зарегистрированный пользователь получает существующие исследования, созданные до 0.3.0.'
            : 'После регистрации вы станете владельцем существующих локальных исследований и сможете приглашать участников по email.'}
        </p>
      </main>
    </div>
  );
}
