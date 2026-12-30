import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { CalendarClock, LoaderCircle, Play, Save, Trash2, TriangleAlert } from 'lucide-react';
import type { CrawlSchedule, CrawlScheduleInput } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { formatDateTime, relativeTime } from '../../lib/format';
import { Badge } from '../ui';

interface ScheduleFormState {
  enabled: boolean;
  rootUrl: string;
  intervalMinutes: string;
  timezone: string;
  maxDepth: string;
  maxPages: string;
  maxPerDomain: string;
  delayMs: string;
  followExternal: boolean;
}

function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

function formFromSchedule(schedule: CrawlSchedule): ScheduleFormState {
  return {
    enabled: schedule.enabled,
    rootUrl: schedule.root_url,
    intervalMinutes: String(schedule.interval_minutes),
    timezone: schedule.timezone,
    maxDepth: String(schedule.max_depth),
    maxPages: String(schedule.max_pages),
    maxPerDomain: String(schedule.max_pages_per_domain),
    delayMs: String(schedule.request_delay_ms),
    followExternal: schedule.follow_external,
  };
}

/** Durable crawl schedule editor for a local (non-demo) research. */
export function ScheduleCard() {
  const {
    workspace,
    system,
    activeJob,
    fetchSchedule,
    saveSchedule,
    deleteSchedule,
    runScheduleNow,
  } = useAtlas();

  const limits = system?.limits;
  const minInterval = limits?.scheduler_min_interval_minutes ?? 15;
  const maxInterval = limits?.scheduler_max_interval_minutes ?? 43200;

  const emptyForm = useCallback(
    (): ScheduleFormState => ({
      enabled: true,
      rootUrl: workspace?.seed_url ?? '',
      intervalMinutes: String(Math.max(minInterval, 60)),
      timezone: browserTimezone(),
      maxDepth: String(limits?.default_depth ?? 1),
      maxPages: String(limits?.default_pages ?? 12),
      maxPerDomain: String(limits?.default_pages_per_domain ?? 8),
      delayMs: String(limits?.default_request_delay_ms ?? 750),
      followExternal: true,
    }),
    [
      limits?.default_depth,
      limits?.default_pages,
      limits?.default_pages_per_domain,
      limits?.default_request_delay_ms,
      minInterval,
      workspace?.seed_url,
    ],
  );

  const [schedule, setSchedule] = useState<CrawlSchedule | null>(null);
  const [form, setForm] = useState<ScheduleFormState>(emptyForm);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const emptyFormRef = useRef(emptyForm);
  emptyFormRef.current = emptyForm;

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const current = await fetchSchedule();
      if (seq !== seqRef.current) return;
      setSchedule(current);
      setForm(current ? formFromSchedule(current) : emptyFormRef.current());
    } catch (err) {
      if (seq !== seqRef.current) return;
      setLoadError(err instanceof Error ? err.message : 'Не удалось загрузить расписание');
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [fetchSchedule]);

  useEffect(() => {
    setSchedule(null);
    setError(null);
    setForm(emptyFormRef.current());
    void load();
  }, [workspace?.id, load]);

  const update = (patch: Partial<ScheduleFormState>) =>
    setForm((current) => ({ ...current, ...patch }));

  const validate = (): { field: string; message: string } | null => {
    const url = form.rootUrl.trim();
    if (!url) return { field: 'schedule-url', message: 'Укажите стартовый URL для расписания.' };
    if (!/^https?:\/\/[^\s]+$/i.test(url)) {
      return {
        field: 'schedule-url',
        message: 'URL должен начинаться с http:// или https:// и не содержать пробелов.',
      };
    }
    const interval = Number(form.intervalMinutes);
    if (!Number.isInteger(interval) || interval < minInterval || interval > maxInterval) {
      return {
        field: 'schedule-interval',
        message: `Интервал — целое число минут от ${minInterval} до ${maxInterval}.`,
      };
    }
    if (!form.timezone.trim()) {
      return { field: 'schedule-timezone', message: 'Укажите часовой пояс, например UTC.' };
    }
    const maxDepth = limits?.max_depth ?? 3;
    const maxPages = limits?.max_pages ?? 50;
    const maxPerDomain = limits?.max_pages_per_domain ?? 20;
    const minDelay = limits?.min_request_delay_ms ?? 250;
    const maxDelay = limits?.max_request_delay_ms ?? 10_000;
    const depth = Number(form.maxDepth);
    if (!Number.isInteger(depth) || depth < 0 || depth > maxDepth) {
      return { field: 'schedule-depth', message: `Глубина — целое число от 0 до ${maxDepth}.` };
    }
    const pages = Number(form.maxPages);
    if (!Number.isInteger(pages) || pages < 1 || pages > maxPages) {
      return {
        field: 'schedule-pages',
        message: `Лимит страниц — целое число от 1 до ${maxPages}.`,
      };
    }
    const perDomain = Number(form.maxPerDomain);
    if (!Number.isInteger(perDomain) || perDomain < 1 || perDomain > maxPerDomain) {
      return {
        field: 'schedule-per-domain',
        message: `Страниц на домен — целое число от 1 до ${maxPerDomain}.`,
      };
    }
    const delay = Number(form.delayMs);
    if (!Number.isInteger(delay) || delay < minDelay || delay > maxDelay) {
      return {
        field: 'schedule-delay',
        message: `Задержка — целое число от ${minDelay} до ${maxDelay} мс.`,
      };
    }
    return null;
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const invalid = validate();
    if (invalid) {
      setError(invalid.message);
      const field = document.getElementById(invalid.field);
      if (field instanceof HTMLElement) field.focus();
      return;
    }
    setError(null);
    setBusy('save');
    try {
      const payload: CrawlScheduleInput = {
        enabled: form.enabled,
        root_url: form.rootUrl.trim(),
        interval_minutes: Number(form.intervalMinutes),
        timezone: form.timezone.trim(),
        max_depth: Number(form.maxDepth),
        max_pages: Number(form.maxPages),
        max_pages_per_domain: Number(form.maxPerDomain),
        follow_external: form.followExternal,
        request_delay_ms: Number(form.delayMs),
      };
      const saved = await saveSchedule(payload);
      setSchedule(saved);
      setForm(formFromSchedule(saved));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось сохранить расписание');
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (busy) return;
    setBusy('delete');
    setError(null);
    try {
      await deleteSchedule();
      setSchedule(null);
      setForm(emptyForm());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось удалить расписание');
    } finally {
      setBusy(null);
    }
  };

  const runNow = async () => {
    if (busy) return;
    setBusy('run');
    setError(null);
    try {
      await runScheduleNow();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось запустить обход по расписанию');
    } finally {
      setBusy(null);
    }
  };

  const activeBusy = Boolean(
    activeJob && ['queued', 'running', 'paused'].includes(activeJob.status),
  );
  const disabled = busy !== null || loading;

  return (
    <section className="panel-section" aria-labelledby="schedule-title">
      <div className="section-head">
        <h3 className="section-title" id="schedule-title">
          Расписание обхода
        </h3>
        {schedule ? (
          <Badge tone={schedule.enabled ? 'confirmed' : 'muted'}>
            {schedule.enabled ? 'включено' : 'выключено'}
          </Badge>
        ) : (
          <span className="section-note">не задано</span>
        )}
      </div>

      {loading && !schedule && (
        <p className="hint" role="status">
          <LoaderCircle size={14} className="spin" aria-hidden="true" /> Загружаем расписание…
        </p>
      )}
      {loadError && (
        <p className="form-error" role="alert">
          <TriangleAlert size={14} aria-hidden="true" /> {loadError}{' '}
          <button type="button" className="link-btn" onClick={() => void load()}>
            Повторить
          </button>
        </p>
      )}

      {schedule && (
        <dl className="schedule-facts">
          <div>
            <dt>Следующий запуск</dt>
            <dd title={formatDateTime(schedule.next_run_at)}>
              {schedule.enabled && schedule.next_run_at
                ? `${formatDateTime(schedule.next_run_at)} · ${relativeTime(schedule.next_run_at)}`
                : 'не запланирован'}
            </dd>
          </div>
          <div>
            <dt>Последний запуск</dt>
            <dd title={formatDateTime(schedule.last_run_at)}>
              {schedule.last_run_at ? formatDateTime(schedule.last_run_at) : 'ещё не запускалось'}
            </dd>
          </div>
          {schedule.last_error && (
            <div>
              <dt>Последняя ошибка</dt>
              <dd className="form-error">{schedule.last_error}</dd>
            </div>
          )}
        </dl>
      )}

      <form className="crawl-form" onSubmit={submit} noValidate>
        <label className="check">
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(event) => update({ enabled: event.target.checked })}
            disabled={disabled}
          />
          <span>
            Включить автоматический обход
            <small>
              Планировщик запускает новую задачу по расписанию и пропускает тик, если в исследовании
              уже идёт обход или он на паузе.
            </small>
          </span>
        </label>

        <div className="field">
          <label htmlFor="schedule-url">Стартовый URL расписания</label>
          <input
            id="schedule-url"
            name="schedule-url"
            type="url"
            className="input input--mono"
            placeholder="https://example.org/"
            value={form.rootUrl}
            onChange={(event) => update({ rootUrl: event.target.value })}
            disabled={disabled}
            autoComplete="off"
            spellCheck={false}
          />
        </div>

        <div className="form-grid form-grid--2">
          <div className="field">
            <label htmlFor="schedule-interval">Интервал, мин</label>
            <input
              id="schedule-interval"
              name="schedule-interval"
              type="number"
              className="input input--mono"
              min={minInterval}
              max={maxInterval}
              step={1}
              value={form.intervalMinutes}
              onChange={(event) => update({ intervalMinutes: event.target.value })}
              disabled={disabled}
            />
          </div>
          <div className="field">
            <label htmlFor="schedule-timezone">Часовой пояс</label>
            <input
              id="schedule-timezone"
              name="schedule-timezone"
              type="text"
              className="input input--mono"
              placeholder="UTC"
              value={form.timezone}
              onChange={(event) => update({ timezone: event.target.value })}
              disabled={disabled}
              autoComplete="off"
              spellCheck={false}
              maxLength={64}
            />
          </div>
          <div className="field">
            <label htmlFor="schedule-depth">Глубина</label>
            <input
              id="schedule-depth"
              name="schedule-depth"
              type="number"
              className="input input--mono"
              min={0}
              max={limits?.max_depth ?? 3}
              step={1}
              value={form.maxDepth}
              onChange={(event) => update({ maxDepth: event.target.value })}
              disabled={disabled}
            />
          </div>
          <div className="field">
            <label htmlFor="schedule-pages">Страниц всего</label>
            <input
              id="schedule-pages"
              name="schedule-pages"
              type="number"
              className="input input--mono"
              min={1}
              max={limits?.max_pages ?? 50}
              step={1}
              value={form.maxPages}
              onChange={(event) => update({ maxPages: event.target.value })}
              disabled={disabled}
            />
          </div>
          <div className="field">
            <label htmlFor="schedule-per-domain">На домен</label>
            <input
              id="schedule-per-domain"
              name="schedule-per-domain"
              type="number"
              className="input input--mono"
              min={1}
              max={limits?.max_pages_per_domain ?? 20}
              step={1}
              value={form.maxPerDomain}
              onChange={(event) => update({ maxPerDomain: event.target.value })}
              disabled={disabled}
            />
          </div>
          <div className="field">
            <label htmlFor="schedule-delay">Задержка, мс</label>
            <input
              id="schedule-delay"
              name="schedule-delay"
              type="number"
              className="input input--mono"
              min={limits?.min_request_delay_ms ?? 250}
              max={limits?.max_request_delay_ms ?? 10_000}
              step={50}
              value={form.delayMs}
              onChange={(event) => update({ delayMs: event.target.value })}
              disabled={disabled}
            />
          </div>
        </div>

        <label className="check">
          <input
            type="checkbox"
            checked={form.followExternal}
            onChange={(event) => update({ followExternal: event.target.checked })}
            disabled={disabled}
          />
          <span>Переходить по внешним ссылкам</span>
        </label>

        <p className="hint">
          Время следующего запуска хранится в UTC; часовой пояс указан для справки. Минимальный
          интервал — {minInterval} мин, максимальный — {maxInterval} мин (30 суток).
        </p>

        {error && (
          <p className="form-error" role="alert">
            <TriangleAlert size={14} aria-hidden="true" /> {error}
          </p>
        )}

        <div className="btn-row">
          <button type="submit" className="btn btn--primary btn--sm" disabled={disabled}>
            {busy === 'save' ? (
              <LoaderCircle size={14} className="spin" aria-hidden="true" />
            ) : (
              <Save size={14} aria-hidden="true" />
            )}
            {schedule ? 'Сохранить расписание' : 'Создать расписание'}
          </button>
          {schedule && (
            <>
              <button
                type="button"
                className="btn btn--sm"
                onClick={() => void runNow()}
                disabled={disabled || activeBusy}
                title={
                  activeBusy
                    ? 'В исследовании уже идёт обход — дождитесь завершения'
                    : 'Запустить обход по расписанию сейчас, не дожидаясь таймера'
                }
              >
                {busy === 'run' ? (
                  <LoaderCircle size={14} className="spin" aria-hidden="true" />
                ) : (
                  <Play size={13} aria-hidden="true" />
                )}
                Запустить сейчас
              </button>
              <button
                type="button"
                className="btn btn--sm btn--danger-ghost"
                onClick={() => void remove()}
                disabled={disabled}
                title="Удалить расписание"
              >
                {busy === 'delete' ? (
                  <LoaderCircle size={14} className="spin" aria-hidden="true" />
                ) : (
                  <Trash2 size={13} aria-hidden="true" />
                )}
                Удалить
              </button>
            </>
          )}
        </div>
        <p className="hint">
          <CalendarClock size={12} aria-hidden="true" /> Расписание создаёт новый обход и новые
          снимки; прошлые снимки и история проверок сохраняются.
        </p>
      </form>
    </section>
  );
}
