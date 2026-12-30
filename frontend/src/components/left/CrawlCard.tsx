import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ChevronDown,
  LoaderCircle,
  Pause,
  Play,
  RotateCcw,
  SlidersHorizontal,
  Square,
  TriangleAlert,
} from 'lucide-react';
import { api } from '../../api/client';
import type { CrawlJob, SystemInfo } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { formatDateTime, formatTime, relativeTime } from '../../lib/format';
import { jobStatusLabel } from '../../lib/labels';
import { RerunForm } from './RerunForm';

interface FormState {
  url: string;
  maxDepth: string;
  maxPages: string;
  maxPerDomain: string;
  delayMs: string;
  followExternal: boolean;
}

function defaultsFrom(system: SystemInfo | null): FormState {
  const limits = system?.limits;
  return {
    url: '',
    maxDepth: String(limits?.default_depth ?? 1),
    maxPages: String(limits?.default_pages ?? 12),
    maxPerDomain: String(limits?.default_pages_per_domain ?? 8),
    delayMs: String(limits?.default_request_delay_ms ?? 750),
    followExternal: true,
  };
}

interface FormError {
  field: string;
  message: string;
}

function validate(form: FormState, system: SystemInfo | null): FormError | null {
  const limits = system?.limits;
  const maxDepth = limits?.max_depth ?? 3;
  const maxPages = limits?.max_pages ?? 50;
  const maxPerDomain = limits?.max_pages_per_domain ?? 20;
  const minDelay = limits?.min_request_delay_ms ?? 250;
  const maxDelay = limits?.max_request_delay_ms ?? 10_000;
  const url = form.url.trim();
  if (!url) return { field: 'url', message: 'Укажите стартовый URL, например https://example.org/' };
  if (!/^https?:\/\/[^\s]+$/i.test(url)) {
    return {
      field: 'url',
      message: 'URL должен начинаться с http:// или https:// и не содержать пробелов.',
    };
  }
  const depth = Number(form.maxDepth);
  if (!Number.isInteger(depth) || depth < 0 || depth > maxDepth) {
    return { field: 'maxDepth', message: `Глубина обхода — целое число от 0 до ${maxDepth}.` };
  }
  const pages = Number(form.maxPages);
  if (!Number.isInteger(pages) || pages < 1 || pages > maxPages) {
    return { field: 'maxPages', message: `Лимит страниц — целое число от 1 до ${maxPages}.` };
  }
  const perDomain = Number(form.maxPerDomain);
  if (!Number.isInteger(perDomain) || perDomain < 1 || perDomain > maxPerDomain) {
    return {
      field: 'maxPerDomain',
      message: `Страниц на домен — целое число от 1 до ${maxPerDomain}.`,
    };
  }
  const delay = Number(form.delayMs);
  if (!Number.isInteger(delay) || delay < minDelay || delay > maxDelay) {
    return {
      field: 'delayMs',
      message: `Задержка между запросами — целое число от ${minDelay} до ${maxDelay} мс.`,
    };
  }
  return null;
}

const RUNNING_STATUSES = new Set(['queued', 'running', 'paused']);
const STATUS_TONE: Record<string, string> = {
  queued: 'slate',
  running: 'verdigris',
  paused: 'ochre',
  completed: 'verdigris',
  failed: 'oxide',
  cancelled: 'muted',
};

function progressOf(job: CrawlJob): { pct: number; done: number; total: number } {
  const done = job.pages_fetched + job.pages_failed + job.pages_skipped;
  if (job.status === 'completed') {
    return { pct: 100, done, total: Math.max(done, 0) };
  }
  const total = Math.max(job.max_pages, job.stats?.total ?? 0, 1);
  return { pct: Math.min(100, Math.round((done / total) * 100)), done, total };
}

function JobBlock({ job, controls }: { job: CrawlJob; controls?: ReactNode }) {
  const progress = progressOf(job);
  const stats = job.stats;
  const events = useMemo(() => [...(job.events ?? [])].reverse().slice(0, 40), [job.events]);
  const tone = STATUS_TONE[job.status] ?? 'muted';
  const active = RUNNING_STATUSES.has(job.status);
  const rerunOf =
    job.rerun_of ??
    (job.config && typeof job.config.rerun_of === 'string' ? job.config.rerun_of : null);
  return (
    <div className={`job ${active ? 'is-active' : ''}`}>
      <div className="job__head">
        <span className={`job__status job__status--${tone}`}>
          <span className="job__dot" aria-hidden="true" />
          {jobStatusLabel(job.status)}
        </span>
        {controls && <div className="job__controls">{controls}</div>}
      </div>
      <p className="job__url" title={job.root_url}>
        {job.root_url}
      </p>
      <div
        className="progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress.pct}
        aria-label="Прогресс обхода"
      >
        <span
          className={`progress__bar progress__bar--${tone}`}
          style={{ width: `${progress.pct}%` }}
        />
      </div>
      <p className="job__stats">
        Загружено <b>{job.pages_fetched}</b> · ошибок <b>{job.pages_failed}</b> · пропущено{' '}
        <b>{job.pages_skipped}</b>
        {(job.pages_not_modified ?? 0) > 0 ? ` · не изменялось ${job.pages_not_modified}` : ''}
        {(job.pages_changed ?? 0) > 0 ? ` · изменилось ${job.pages_changed}` : ''}
        {(job.pages_removed ?? 0) > 0 ? ` · удалено (404/410) ${job.pages_removed}` : ''}
        {job.max_pages ? ` · лимит ${job.max_pages}` : ''}
        {typeof job.nodes_discovered === 'number' && job.nodes_discovered > 0
          ? ` · объектов ${job.nodes_discovered}`
          : ''}
      </p>
      {rerunOf && (
        <p className="job__queue">
          Повтор обхода <span className="mono">{rerunOf.slice(0, 8)}</span>
        </p>
      )}
      {stats && active && (
        <p className="job__queue">
          Очередь: {stats.queued ?? 0} · в работе: {stats.running ?? 0} · загружено:{' '}
          {stats.fetched ?? 0} · пропущено: {stats.skipped ?? 0} · ошибок: {stats.error ?? 0}
        </p>
      )}
      {job.status === 'queued' && (
        <p className="job__queue">
          Задача ждёт обработчика.{job.queue === 'redis' ? ' Очередь Redis — запустите воркер, если он ещё не работает.' : ''}
        </p>
      )}
      {job.error && (
        <p className="job__error" role="alert">
          <TriangleAlert size={13} aria-hidden="true" /> {job.error}
        </p>
      )}
      <p className="job__times">
        {job.started_at ? `Начат ${formatDateTime(job.started_at)}` : 'Ещё не начат'}
        {job.finished_at ? ` · завершён ${relativeTime(job.finished_at)}` : ''}
      </p>
      {events.length > 0 && (
        <details className="job-log" open={job.status === 'running' || job.status === 'queued'}>
          <summary>
            <ChevronDown size={14} className="job-log__chevron" aria-hidden="true" />
            Журнал обхода <span className="job-log__count">{job.events?.length ?? 0}</span>
          </summary>
          <ol className="job-log__list">
            {events.map((event) => (
              <li key={event.id} className={`job-log__item job-log__item--${event.level}`}>
                <time dateTime={event.created_at ?? undefined}>{formatTime(event.created_at)}</time>
                <span>{event.message}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}

/**
 * Crawl form + live job monitor for the active local research.
 * Locks form submission while a job is active; shows pause / resume / cancel.
 */
export function CrawlCard() {
  const {
    system,
    workspaceId,
    jobs,
    activeJob,
    crawlStarting,
    crawlPrefill,
    consumeCrawlPrefill,
    startCrawl,
    rerunCrawl,
    pauseCrawl,
    resumeCrawl,
    cancelCrawl,
  } = useAtlas();

  const [form, setForm] = useState<FormState>(() => defaultsFrom(system));
  const [error, setError] = useState<string | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const [inspected, setInspected] = useState<CrawlJob | null>(null);
  const [inspectLoading, setInspectLoading] = useState<string | null>(null);
  const [rerunTarget, setRerunTarget] = useState<CrawlJob | null>(null);

  // Reset to server defaults when the research or the system limits change.
  useEffect(() => {
    setForm(defaultsFrom(system));
    setError(null);
    setInspected(null);
    setRerunTarget(null);
  }, [workspaceId, system]);

  // URL chosen from web-search hints in the top bar.
  useEffect(() => {
    if (!crawlPrefill) return;
    setForm((current) => ({ ...current, url: crawlPrefill.url }));
    setError(null);
    consumeCrawlPrefill();
  }, [crawlPrefill, consumeCrawlPrefill]);

  const limits = system?.limits;
  const activeBusy = Boolean(activeJob && RUNNING_STATUSES.has(activeJob.status));
  const disabled = activeBusy || crawlStarting;
  const history = jobs.filter((job) => job.id !== activeJob?.id).slice(0, 5);

  const update = (patch: Partial<FormState>) => setForm((current) => ({ ...current, ...patch }));

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabled) return;
    const invalid = validate(form, system);
    if (invalid) {
      setError(invalid.message);
      const field = formRef.current?.elements.namedItem(invalid.field);
      if (field instanceof HTMLElement) field.focus();
      return;
    }
    setError(null);
    try {
      await startCrawl({
        url: form.url.trim(),
        max_depth: Number(form.maxDepth),
        max_pages: Number(form.maxPages),
        max_pages_per_domain: Number(form.maxPerDomain),
        follow_external: form.followExternal,
        request_delay_ms: Number(form.delayMs),
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось запустить обход');
    }
  };

  const toggleInspect = async (job: CrawlJob) => {
    if (inspected?.id === job.id) {
      setInspected(null);
      return;
    }
    setInspectLoading(job.id);
    try {
      const full = await api.job(job.id);
      setInspected(full);
    } catch {
      setError('Не удалось загрузить журнал обхода');
    } finally {
      setInspectLoading(null);
    }
  };

  const queueLabel =
    system?.crawler.queue === 'redis' ? 'очередь Redis' : 'встроенный обработчик';

  return (
    <section className="panel-section" aria-labelledby="crawl-title">
      <div className="section-head">
        <h3 className="section-title" id="crawl-title">
          Обход сайта
        </h3>
        {system && <span className="section-note">{queueLabel}</span>}
      </div>

      <form ref={formRef} className="crawl-form" onSubmit={submit} noValidate>
        <div className="field">
          <label htmlFor="crawl-url">Стартовый URL</label>
          <input
            id="crawl-url"
            name="url"
            type="url"
            inputMode="url"
            className="input input--mono"
            placeholder="https://example.org/"
            value={form.url}
            onChange={(event) => update({ url: event.target.value })}
            disabled={disabled}
            autoComplete="off"
            spellCheck={false}
            aria-describedby="crawl-url-hint"
          />
        </div>

        <div className="form-grid form-grid--2">
          <div className="field">
            <label htmlFor="crawl-depth">Глубина</label>
            <input
              id="crawl-depth"
              name="maxDepth"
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
            <label htmlFor="crawl-pages">Страниц всего</label>
            <input
              id="crawl-pages"
              name="maxPages"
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
            <label htmlFor="crawl-per-domain">На домен</label>
            <input
              id="crawl-per-domain"
              name="maxPerDomain"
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
            <label htmlFor="crawl-delay">Задержка, мс</label>
            <input
              id="crawl-delay"
              name="delayMs"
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
          <span>
            Переходить по внешним ссылкам
            <small>Выключите, чтобы обход остался внутри стартового домена.</small>
          </span>
        </label>

        {error && (
          <p className="form-error" role="alert">
            <TriangleAlert size={14} aria-hidden="true" /> {error}
          </p>
        )}

        <button type="submit" className="btn btn--primary btn--block" disabled={disabled}>
          {crawlStarting ? (
            <LoaderCircle size={15} className="spin" aria-hidden="true" />
          ) : (
            <Play size={15} aria-hidden="true" />
          )}
          {activeBusy ? 'Обход уже идёт' : crawlStarting ? 'Запускаем…' : 'Запустить обход'}
        </button>

        <p className="hint" id="crawl-url-hint">
          Только HTTP/HTTPS · robots.txt соблюдается · localhost, приватные адреса и metadata
          заблокированы · без обхода авторизации, CAPTCHA и paywall.
          {limits
            ? ` Лимиты сервера: глубина ≤ ${limits.max_depth}, страниц ≤ ${limits.max_pages}, на домен ≤ ${limits.max_pages_per_domain}, задержка ${limits.min_request_delay_ms}–${limits.max_request_delay_ms} мс.`
            : ''}
        </p>
      </form>

      {activeJob && (
        <div className="job-wrap" aria-live="polite">
          <JobBlock
            job={activeJob}
            controls={
              <>
                {(activeJob.status === 'running' || activeJob.status === 'queued') && (
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => void pauseCrawl()}
                    title="Приостановить обход"
                  >
                    <Pause size={13} aria-hidden="true" /> Пауза
                  </button>
                )}
                {activeJob.status === 'paused' && (
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => void resumeCrawl()}
                    title="Продолжить обход"
                  >
                    <Play size={13} aria-hidden="true" /> Продолжить
                  </button>
                )}
                {RUNNING_STATUSES.has(activeJob.status) && (
                  <button
                    type="button"
                    className="btn btn--sm btn--danger-ghost"
                    onClick={() => void cancelCrawl()}
                    title="Отменить обход"
                  >
                    <Square size={12} aria-hidden="true" /> Отменить
                  </button>
                )}
                {!RUNNING_STATUSES.has(activeJob.status) && (
                  <>
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() => void rerunCrawl(activeJob.id).catch(() => undefined)}
                      disabled={crawlStarting}
                      title="Повторить этот обход с теми же параметрами"
                    >
                      <RotateCcw size={12} aria-hidden="true" /> Повторить
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() => setRerunTarget(activeJob)}
                      disabled={crawlStarting}
                      title="Повторить обход с другими параметрами или списком URL"
                    >
                      <SlidersHorizontal size={12} aria-hidden="true" /> Параметры
                    </button>
                  </>
                )}
              </>
            }
          />
        </div>
      )}

      {history.length > 0 && (
        <details className="job-history">
          <summary>
            <ChevronDown size={14} className="job-log__chevron" aria-hidden="true" />
            Прошлые обходы <span className="job-log__count">{history.length}</span>
          </summary>
          <ul className="job-history__list">
            {history.map((job) => (
              <li key={job.id} className="job-history__item">
                <div className="job-history__row">
                  <span className={`job__status job__status--${STATUS_TONE[job.status] ?? 'muted'}`}>
                    <span className="job__dot" aria-hidden="true" />
                    {jobStatusLabel(job.status)}
                  </span>
                  <span className="job-history__meta">
                    {job.pages_fetched} стр. · {relativeTime(job.finished_at ?? job.created_at)}
                  </span>
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() => void toggleInspect(job)}
                    disabled={inspectLoading === job.id}
                  >
                    {inspectLoading === job.id
                      ? 'Загрузка…'
                      : inspected?.id === job.id
                        ? 'Скрыть'
                        : 'Журнал'}
                  </button>
                </div>
                <span className="job-history__url" title={job.root_url}>
                  {job.root_url}
                </span>
                {activeJob?.id !== job.id && (
                  <div className="job-history__actions">
                    <button
                      type="button"
                      className="btn btn--sm btn--ghost"
                      onClick={() => void rerunCrawl(job.id).catch(() => undefined)}
                      disabled={disabled}
                      title="Повторить обход с теми же параметрами"
                    >
                      <RotateCcw size={12} aria-hidden="true" /> Повторить
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm btn--ghost"
                      onClick={() => setRerunTarget(job)}
                      disabled={disabled}
                      title="Повторить обход с другими параметрами или списком URL"
                    >
                      <SlidersHorizontal size={12} aria-hidden="true" /> Параметры
                    </button>
                  </div>
                )}
                {inspected?.id === job.id && <JobBlock job={inspected} />}
                {rerunTarget?.id === job.id && (
                  <RerunForm job={rerunTarget} onCancel={() => setRerunTarget(null)} />
                )}
              </li>
            ))}
          </ul>
        </details>
      )}

      {rerunTarget && rerunTarget.id === activeJob?.id && (
        <RerunForm job={rerunTarget} onCancel={() => setRerunTarget(null)} />
      )}
    </section>
  );
}
