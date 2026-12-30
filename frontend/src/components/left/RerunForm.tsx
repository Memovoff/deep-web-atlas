import { useState, type FormEvent } from 'react';
import { LoaderCircle, Play, TriangleAlert, X } from 'lucide-react';
import type { CrawlJob, CrawlRerunInput, SystemInfo } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';

interface RerunState {
  url: string;
  extraUrls: string;
  maxDepth: string;
  maxPages: string;
  maxPerDomain: string;
  delayMs: string;
  followExternal: boolean;
}

function initialState(job: CrawlJob): RerunState {
  return {
    url: job.root_url,
    extraUrls: '',
    maxDepth: String(job.max_depth),
    maxPages: String(job.max_pages),
    maxPerDomain: String(job.max_pages_per_domain),
    delayMs: String(job.request_delay_ms),
    followExternal: job.follow_external,
  };
}

function parseUrls(text: string): string[] {
  return text
    .split(/[\n,]+/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function validateRerun(
  form: RerunState,
  system: SystemInfo | null,
): { field: string; message: string } | null {
  const limits = system?.limits;
  const maxDepth = limits?.max_depth ?? 3;
  const maxPages = limits?.max_pages ?? 50;
  const maxPerDomain = limits?.max_pages_per_domain ?? 20;
  const minDelay = limits?.min_request_delay_ms ?? 250;
  const maxDelay = limits?.max_request_delay_ms ?? 10_000;
  const urlPattern = /^https?:\/\/[^\s]+$/i;
  const mainUrl = form.url.trim();
  const extra = parseUrls(form.extraUrls);
  if (!mainUrl && extra.length === 0) {
    return { field: 'rerun-url', message: 'Укажите стартовый URL или список URL.' };
  }
  for (const candidate of [...(mainUrl ? [mainUrl] : []), ...extra]) {
    if (!urlPattern.test(candidate)) {
      return {
        field: 'rerun-url',
        message: `URL должен начинаться с http:// или https:// и не содержать пробелов: ${candidate.slice(0, 60)}`,
      };
    }
  }
  const depth = Number(form.maxDepth);
  if (!Number.isInteger(depth) || depth < 0 || depth > maxDepth) {
    return { field: 'rerun-depth', message: `Глубина — целое число от 0 до ${maxDepth}.` };
  }
  const pages = Number(form.maxPages);
  if (!Number.isInteger(pages) || pages < 1 || pages > maxPages) {
    return { field: 'rerun-pages', message: `Лимит страниц — целое число от 1 до ${maxPages}.` };
  }
  const totalUrls = (mainUrl ? 1 : 0) + new Set(extra).size;
  if (totalUrls > pages) {
    return {
      field: 'rerun-extra',
      message: `Количество URL (${totalUrls}) не может превышать лимит страниц (${pages}).`,
    };
  }
  const perDomain = Number(form.maxPerDomain);
  if (!Number.isInteger(perDomain) || perDomain < 1 || perDomain > maxPerDomain) {
    return {
      field: 'rerun-per-domain',
      message: `Страниц на домен — целое число от 1 до ${maxPerDomain}.`,
    };
  }
  const delay = Number(form.delayMs);
  if (!Number.isInteger(delay) || delay < minDelay || delay > maxDelay) {
    return {
      field: 'rerun-delay',
      message: `Задержка — целое число от ${minDelay} до ${maxDelay} мс.`,
    };
  }
  return null;
}

/** Rerun a finished crawl with edited limits or an explicit URL list. */
export function RerunForm({
  job,
  onCancel,
}: {
  job: CrawlJob;
  onCancel: () => void;
}) {
  const { system, rerunCrawl, crawlStarting, activeJob } = useAtlas();
  const [form, setForm] = useState<RerunState>(() => initialState(job));
  const [error, setError] = useState<string | null>(null);
  const limits = system?.limits;
  const busy = crawlStarting;
  const activeBusy = Boolean(activeJob && ['queued', 'running', 'paused'].includes(activeJob.status));

  const update = (patch: Partial<RerunState>) => setForm((current) => ({ ...current, ...patch }));

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || activeBusy) return;
    const invalid = validateRerun(form, system);
    if (invalid) {
      setError(invalid.message);
      const field = document.getElementById(invalid.field);
      if (field instanceof HTMLElement) field.focus();
      return;
    }
    setError(null);
    const mainUrl = form.url.trim();
    const extra = parseUrls(form.extraUrls);
    const input: CrawlRerunInput = {
      max_depth: Number(form.maxDepth),
      max_pages: Number(form.maxPages),
      max_pages_per_domain: Number(form.maxPerDomain),
      follow_external: form.followExternal,
      request_delay_ms: Number(form.delayMs),
    };
    if (mainUrl) input.url = mainUrl;
    if (extra.length > 0) input.urls = [...(mainUrl ? [mainUrl] : []), ...extra];
    try {
      await rerunCrawl(job.id, input);
      onCancel();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось повторить обход');
    }
  };

  return (
    <form className="rerun-form" onSubmit={submit} noValidate aria-label="Повторный обход с параметрами">
      <div className="section-head">
        <h4 className="section-title section-title--sm">Повтор обхода с параметрами</h4>
        <button
          type="button"
          className="iconbtn iconbtn--xs"
          onClick={onCancel}
          aria-label="Закрыть форму повтора"
          title="Закрыть"
        >
          <X size={13} aria-hidden="true" />
        </button>
      </div>
      <p className="hint">
        Исходный обход: <span className="mono">{job.id.slice(0, 8)}</span>. Создаётся новая задача;
        история и снимки прошлого обхода не перезаписываются.
      </p>
      <div className="field">
        <label htmlFor="rerun-url">Стартовый URL</label>
        <input
          id="rerun-url"
          name="rerun-url"
          type="url"
          className="input input--mono"
          value={form.url}
          onChange={(event) => update({ url: event.target.value })}
          disabled={busy}
          autoComplete="off"
          spellCheck={false}
        />
      </div>
      <div className="field">
        <label htmlFor="rerun-extra">
          Дополнительные URL <span className="label-optional">необязательно, по одному в строке</span>
        </label>
        <textarea
          id="rerun-extra"
          name="rerun-extra"
          className="input input--mono textarea"
          rows={2}
          placeholder="https://example.org/page-a"
          value={form.extraUrls}
          onChange={(event) => update({ extraUrls: event.target.value })}
          disabled={busy}
          spellCheck={false}
        />
      </div>
      <div className="form-grid form-grid--2">
        <div className="field">
          <label htmlFor="rerun-depth">Глубина</label>
          <input
            id="rerun-depth"
            name="rerun-depth"
            type="number"
            className="input input--mono"
            min={0}
            max={limits?.max_depth ?? 3}
            step={1}
            value={form.maxDepth}
            onChange={(event) => update({ maxDepth: event.target.value })}
            disabled={busy}
          />
        </div>
        <div className="field">
          <label htmlFor="rerun-pages">Страниц всего</label>
          <input
            id="rerun-pages"
            name="rerun-pages"
            type="number"
            className="input input--mono"
            min={1}
            max={limits?.max_pages ?? 50}
            step={1}
            value={form.maxPages}
            onChange={(event) => update({ maxPages: event.target.value })}
            disabled={busy}
          />
        </div>
        <div className="field">
          <label htmlFor="rerun-per-domain">На домен</label>
          <input
            id="rerun-per-domain"
            name="rerun-per-domain"
            type="number"
            className="input input--mono"
            min={1}
            max={limits?.max_pages_per_domain ?? 20}
            step={1}
            value={form.maxPerDomain}
            onChange={(event) => update({ maxPerDomain: event.target.value })}
            disabled={busy}
          />
        </div>
        <div className="field">
          <label htmlFor="rerun-delay">Задержка, мс</label>
          <input
            id="rerun-delay"
            name="rerun-delay"
            type="number"
            className="input input--mono"
            min={limits?.min_request_delay_ms ?? 250}
            max={limits?.max_request_delay_ms ?? 10_000}
            step={50}
            value={form.delayMs}
            onChange={(event) => update({ delayMs: event.target.value })}
            disabled={busy}
          />
        </div>
      </div>
      <label className="check">
        <input
          type="checkbox"
          checked={form.followExternal}
          onChange={(event) => update({ followExternal: event.target.checked })}
          disabled={busy}
        />
        <span>Переходить по внешним ссылкам</span>
      </label>
      {error && (
        <p className="form-error" role="alert">
          <TriangleAlert size={14} aria-hidden="true" /> {error}
        </p>
      )}
      <div className="btn-row">
        <button type="submit" className="btn btn--primary btn--sm" disabled={busy || activeBusy}>
          {busy ? (
            <LoaderCircle size={14} className="spin" aria-hidden="true" />
          ) : (
            <Play size={13} aria-hidden="true" />
          )}
          {activeBusy ? 'Дождитесь завершения активного обхода' : 'Запустить повтор'}
        </button>
        <button type="button" className="btn btn--sm" onClick={onCancel} disabled={busy}>
          Отмена
        </button>
      </div>
    </form>
  );
}
