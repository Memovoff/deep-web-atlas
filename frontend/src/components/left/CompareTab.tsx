import { useEffect, useMemo, useState, type ReactNode } from 'react';
import {
  GitCompareArrows,
  Layers,
  LoaderCircle,
  RotateCcw,
  TriangleAlert,
  X,
} from 'lucide-react';
import type { CrawlJob } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { COMPARE_FIELD_LABELS, compareStatusLabel, jobStatusLabel } from '../../lib/labels';
import { formatDateTime, relativeTime, shortTitle, shortUrl } from '../../lib/format';
import { Badge } from '../ui';

const ACTIVE = new Set(['queued', 'running', 'paused']);

function jobOptionLabel(job: CrawlJob): string {
  const when = formatDateTime(job.finished_at ?? job.created_at);
  return `${when} · ${jobStatusLabel(job.status)} · ${shortUrl(job.root_url, 34)} · ${job.pages_fetched} стр.`;
}

function finish(reason: string): string {
  if (reason === 'http_404') return 'HTTP 404';
  if (reason === 'http_410') return 'HTTP 410';
  if (reason === 'page_changed_between_crawls') return 'содержимое или метаданные изменились';
  if (reason === 'observed_after_unavailable_in_base') {
    return 'в базовом обходе страница была недоступна';
  }
  if (reason === 'not_successfully_observed_in_base') {
    return 'в базовом обходе не было успешного наблюдения';
  }
  return reason;
}

/** Crawl-to-crawl comparison: honest diffs, explicit not_checked and map overlay. */
export function CompareTab() {
  const {
    mode,
    workspaceId,
    jobs,
    comparison,
    comparisonLoading,
    comparisonError,
    runComparison,
    clearComparison,
    selectNode,
  } = useAtlas();

  const completedJobs = useMemo(
    () => jobs.filter((job) => !ACTIVE.has(job.status)),
    [jobs],
  );
  const [baseId, setBaseId] = useState('');
  const [headId, setHeadId] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);

  // Keep selectors valid as jobs load or refresh; default to the two latest finished crawls.
  useEffect(() => {
    const ids = completedJobs.map((job) => job.id);
    if (ids.length === 0) {
      setBaseId('');
      setHeadId('');
      return;
    }
    setHeadId((current) => {
      if (current && ids.includes(current)) return current;
      return ids[0];
    });
    setBaseId((current) => {
      if (current && ids.includes(current)) return current;
      return ids[1] ?? '';
    });
  }, [completedJobs]);

  const submit = async () => {
    if (!baseId || !headId) {
      setLocalError('Выберите два завершённых обхода.');
      return;
    }
    if (baseId === headId) {
      setLocalError('Базовый и проверяемый обход должны быть разными.');
      return;
    }
    setLocalError(null);
    await runComparison(baseId, headId);
  };

  if (mode !== 'local') {
    return (
      <section className="panel-section" aria-labelledby="compare-global-title">
        <div className="section-head">
          <h3 className="section-title" id="compare-global-title">
            Сравнение обходов
          </h3>
        </div>
        <p className="hint">
          Сравнение двух обходов доступно в локальном исследовании: откройте его из вкладки
          «Исследования».
        </p>
      </section>
    );
  }

  const partial = comparison?.coverage.base_partial || comparison?.coverage.head_partial;

  return (
    <div className="stack compare">
      <section className="panel-section" aria-labelledby="compare-title">
        <div className="section-head">
          <h3 className="section-title" id="compare-title">
            Сравнение обходов
          </h3>
          {comparison && <Badge tone="muted">наложение на карте</Badge>}
        </div>
        <p className="hint">
          Сравниваются снимки страниц двух обходов одного исследования. Удалённой считается только
          страница, по которой новый обход получил явный ответ 404 или 410. Неудачная проверка
          (403, 429, 5xx, таймаут, robots.txt) и непроверенная страница попадают в «не проверено».
        </p>

        {completedJobs.length < 2 ? (
          <p className="notice notice--warn" role="status">
            Для сравнения нужно минимум два завершённых обхода в этом исследовании. Запустите
            повторный обход с теми же URL или измените параметры.
          </p>
        ) : (
          <div className="stack stack--sm">
            <div className="field">
              <label htmlFor="compare-base">Базовый обход (было)</label>
              <select
                id="compare-base"
                className="input compare__select"
                value={baseId}
                onChange={(event) => setBaseId(event.target.value)}
                disabled={comparisonLoading}
              >
                <option value="">Выберите обход…</option>
                {completedJobs.map((job) => (
                  <option key={job.id} value={job.id}>
                    {jobOptionLabel(job)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="compare-head">Проверяемый обход (стало)</label>
              <select
                id="compare-head"
                className="input compare__select"
                value={headId}
                onChange={(event) => setHeadId(event.target.value)}
                disabled={comparisonLoading}
              >
                <option value="">Выберите обход…</option>
                {completedJobs.map((job) => (
                  <option key={job.id} value={job.id}>
                    {jobOptionLabel(job)}
                  </option>
                ))}
              </select>
            </div>
            {(localError || comparisonError) && (
              <p className="form-error" role="alert">
                <TriangleAlert size={14} aria-hidden="true" /> {localError ?? comparisonError}
              </p>
            )}
            <div className="btn-row">
              <button
                type="button"
                className="btn btn--primary btn--sm"
                onClick={() => void submit()}
                disabled={comparisonLoading || !baseId || !headId}
              >
                {comparisonLoading ? (
                  <LoaderCircle size={14} className="spin" aria-hidden="true" />
                ) : (
                  <GitCompareArrows size={14} aria-hidden="true" />
                )}
                Сравнить и показать на карте
              </button>
              {comparison && (
                <>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => void submit()}
                    disabled={comparisonLoading}
                    title="Перестроить сравнение для выбранных обходов"
                  >
                    <RotateCcw size={13} aria-hidden="true" /> Обновить
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm btn--ghost"
                    onClick={clearComparison}
                    title="Снять наложение сравнения с карты"
                  >
                    <X size={13} aria-hidden="true" /> Снять наложение
                  </button>
                </>
              )}
            </div>
          </div>
        )}
      </section>

      {comparison && (
        <>
          <section className="panel-section" aria-labelledby="compare-summary-title">
            <div className="section-head">
              <h4 className="section-title section-title--sm" id="compare-summary-title">
                Сводка различий
              </h4>
              <span className="section-note">
                {comparison.base_job.snapshot_count} → {comparison.head_job.snapshot_count} снимков
              </span>
            </div>
            <dl className="compare-summary">
              <div className="compare-summary__cell compare-summary__cell--added">
                <dt>Добавлено</dt>
                <dd>{comparison.summary.added}</dd>
              </div>
              <div className="compare-summary__cell compare-summary__cell--changed">
                <dt>Изменено</dt>
                <dd>{comparison.summary.changed}</dd>
              </div>
              <div className="compare-summary__cell compare-summary__cell--removed">
                <dt>Удалено (404/410)</dt>
                <dd>{comparison.summary.removed}</dd>
              </div>
              <div className="compare-summary__cell compare-summary__cell--not-checked">
                <dt>Не проверено</dt>
                <dd>{comparison.summary.not_checked}</dd>
              </div>
              <div className="compare-summary__cell">
                <dt>Без изменений</dt>
                <dd>{comparison.summary.unchanged}</dd>
              </div>
              <div className="compare-summary__cell">
                <dt>Ссылок +/−</dt>
                <dd>
                  +{comparison.summary.links_added} / −{comparison.summary.links_removed}
                </dd>
              </div>
            </dl>
            <p className="fine-print">
              База: <span className="mono">{comparison.base_job.id.slice(0, 8)}</span> ·{' '}
              {formatDateTime(comparison.base_job.finished_at ?? comparison.base_job.created_at)}
              {comparison.base_job.partial ? ' · частичный обход' : ''}. Проверяемый:{' '}
              <span className="mono">{comparison.head_job.id.slice(0, 8)}</span> ·{' '}
              {formatDateTime(comparison.head_job.finished_at ?? comparison.head_job.created_at)}
              {comparison.head_job.partial ? ' · частичный обход' : ''}.
            </p>
            {comparison.coverage.notes.length > 0 && (
              <ul className="compare-notes" role="note">
                {comparison.coverage.notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            )}
            {partial && (
              <p className="notice notice--warn">
                Хотя бы один обход частичный (лимиты, ошибки или пропуски). Отсутствие страницы в
                таком обходе не доказывает её удаление.
              </p>
            )}
            <p className="fine-print">
              Наложение на карте: <span className="mono">{compareStatusLabel('added')}</span> —{' '}
              зелёный, <span className="mono">{compareStatusLabel('changed')}</span> — охра,{' '}
              <span className="mono">{compareStatusLabel('removed')}</span> — оксид,{' '}
              <span className="mono">{compareStatusLabel('not_checked')}</span> — синий.
              Пунктирные/квадратные узлы-призраки показывают отсутствующие или новые элементы и не
              являются записями базы.
            </p>
          </section>

          <ComparePagesGroup
            title="Новые страницы"
            count={comparison.pages.added.length}
            open={comparison.pages.added.length > 0}
          >
            {comparison.pages.added.map((item) => (
              <li key={item.node_id} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="confirmed">{compareStatusLabel('added')}</Badge>
                  <button
                    type="button"
                    className="link-btn compare-item__title"
                    onClick={() => selectNode(item.node_id)}
                    title="Открыть досье страницы"
                  >
                    {shortTitle(item.title ?? item.url, 48)}
                  </button>
                </div>
                <p className="compare-item__url mono" title={item.url}>
                  {shortUrl(item.url, 52)}
                </p>
                <p className="fine-print">
                  {finish(item.reason)} · HTTP {item.node.http_status ?? '—'} ·{' '}
                  {formatDateTime(item.node.fetched_at)}
                </p>
              </li>
            ))}
          </ComparePagesGroup>

          <ComparePagesGroup
            title="Изменённые страницы"
            count={comparison.pages.changed.length}
            open={comparison.pages.changed.length > 0}
          >
            {comparison.pages.changed.map((item) => (
              <li key={item.node_id} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="unverified">{compareStatusLabel('changed')}</Badge>
                  <button
                    type="button"
                    className="link-btn compare-item__title"
                    onClick={() => selectNode(item.node_id)}
                    title="Открыть досье страницы"
                  >
                    {shortTitle(item.new.title ?? item.url, 48)}
                  </button>
                </div>
                <p className="compare-item__url mono" title={item.url}>
                  {shortUrl(item.url, 52)}
                </p>
                <p className="fine-print">
                  Поля:{' '}
                  {item.changed_fields
                    .map((field) => COMPARE_FIELD_LABELS[field] ?? field)
                    .join(', ')}
                  {item.content_changed ? ' · содержимое изменилось' : ''}
                </p>
                {item.old.title !== item.new.title && (
                  <p className="compare-item__diff">
                    Заголовок: «{shortTitle(item.old.title ?? '—', 38)}» → «
                    {shortTitle(item.new.title ?? '—', 38)}»
                  </p>
                )}
                <p className="compare-item__diff">
                  Слов: {item.old.word_count} → {item.new.word_count} · хеш{' '}
                  <span className="mono">
                    {(item.old.content_hash ?? '—').slice(0, 10)} →{' '}
                    {(item.new.content_hash ?? '—').slice(0, 10)}
                  </span>
                </p>
                <p className="fine-print">
                  {formatDateTime(item.old.fetched_at)} → {formatDateTime(item.new.fetched_at)}
                </p>
              </li>
            ))}
          </ComparePagesGroup>

          <ComparePagesGroup
            title="Удалённые страницы (только 404/410)"
            count={comparison.pages.removed.length}
            open={comparison.pages.removed.length > 0}
          >
            {comparison.pages.removed.map((item) => (
              <li key={item.node_id} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="rejected">{compareStatusLabel('removed')}</Badge>
                  <button
                    type="button"
                    className="link-btn compare-item__title"
                    onClick={() => selectNode(item.node_id)}
                    title="Открыть досье страницы"
                  >
                    {shortTitle(item.title ?? item.url, 48)}
                  </button>
                </div>
                <p className="compare-item__url mono" title={item.url}>
                  {shortUrl(item.url, 52)}
                </p>
                <p className="fine-print">
                  {finish(item.reason)} · подтверждено явным ответом сервера ·{' '}
                  {formatDateTime(item.base.fetched_at)}
                </p>
              </li>
            ))}
          </ComparePagesGroup>

          <ComparePagesGroup
            title="Не проверено (не считается удалением)"
            count={comparison.pages.not_checked.length}
            open={comparison.pages.not_checked.length > 0}
          >
            {comparison.pages.not_checked.map((item) => (
              <li key={item.node_id} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="hypothesis">{compareStatusLabel('not_checked')}</Badge>
                  <button
                    type="button"
                    className="link-btn compare-item__title"
                    onClick={() => selectNode(item.node_id)}
                    title="Открыть досье страницы"
                  >
                    {shortTitle(item.title ?? item.url, 48)}
                  </button>
                </div>
                <p className="compare-item__url mono" title={item.url}>
                  {shortUrl(item.url, 52)}
                </p>
                <p className="fine-print">
                  {item.status === 'unavailable'
                    ? 'Проверка не удалась'
                    : 'Страница не проверялась в новом обходе'}
                  {item.detail ? ` · ${item.detail}` : ''}
                  {item.head?.http_status ? ` · HTTP ${item.head.http_status}` : ''}
                </p>
              </li>
            ))}
          </ComparePagesGroup>

          <ComparePagesGroup
            title="Ссылки: появились"
            count={comparison.links.added.length}
            open={comparison.links.added.length > 0}
          >
            {comparison.links.added.map((link, index) => (
              <li key={`${link.source_node_id}-${link.target_url}-${index}`} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="confirmed">+ ссылка</Badge>
                  <span className="compare-item__title">
                    {shortTitle(link.source_title ?? link.source_url, 36)}
                  </span>
                </div>
                <p className="compare-item__url mono" title={link.target_url}>
                  → {shortUrl(link.target_url, 52)}
                  {link.is_external ? ' · внешняя' : ''}
                </p>
                {link.anchor && (
                  <blockquote className="excerpt excerpt--sm">{link.anchor}</blockquote>
                )}
              </li>
            ))}
          </ComparePagesGroup>

          <ComparePagesGroup
            title="Ссылки: исчезли из успешно проверенных страниц"
            count={comparison.links.removed.length}
            open={comparison.links.removed.length > 0}
          >
            {comparison.links.removed.map((link, index) => (
              <li key={`${link.source_node_id}-${link.target_url}-${index}`} className="compare-item">
                <div className="compare-item__head">
                  <Badge tone="rejected">− ссылка</Badge>
                  <span className="compare-item__title">
                    {shortTitle(link.source_title ?? link.source_url, 36)}
                  </span>
                </div>
                <p className="compare-item__url mono" title={link.target_url}>
                  → {shortUrl(link.target_url, 52)}
                </p>
              </li>
            ))}
          </ComparePagesGroup>

          {comparison.links.sources_not_compared.length > 0 && (
            <ComparePagesGroup
              title="Источники ссылок, не сравненные полностью"
              count={comparison.links.sources_not_compared.length}
              open={false}
            >
              {comparison.links.sources_not_compared.map((source) => (
                <li key={source.node_id} className="compare-item">
                  <div className="compare-item__head">
                    <Badge tone="muted">не сравнено</Badge>
                    <span className="compare-item__title">
                      {shortTitle(source.title ?? source.url, 44)}
                    </span>
                  </div>
                  <p className="compare-item__url mono">{shortUrl(source.url, 52)}</p>
                  <p className="fine-print">
                    В базе: {source.base_status} · в проверяемом: {source.head_status}. Различия
                    ссылок для этой страницы не рассчитывались.
                  </p>
                </li>
              ))}
            </ComparePagesGroup>
          )}

          <ComparePagesGroup
            title="Без изменений"
            count={comparison.pages.unchanged.length}
            open={false}
          >
            {comparison.pages.unchanged.map((item) => (
              <li key={item.node_id} className="compare-item compare-item--compact">
                <button
                  type="button"
                  className="link-btn compare-item__title"
                  onClick={() => selectNode(item.node_id)}
                  title="Открыть досье страницы"
                >
                  {shortTitle(item.title ?? item.url, 48)}
                </button>
                <span className="fine-print">
                  {' '}
                  · {formatDateTime(item.fetched_at)} ·{' '}
                  <span className="mono">{item.content_hash?.slice(0, 10) ?? '—'}</span>
                </span>
              </li>
            ))}
          </ComparePagesGroup>
        </>
      )}

      {workspaceId && !comparison && !comparisonLoading && completedJobs.length >= 2 && (
        <p className="hint">
          <Layers size={13} aria-hidden="true" /> После сравнения на карте появится наложение
          статусов, а в списке — сгруппированные различия.
        </p>
      )}
    </div>
  );
}

function ComparePagesGroup({
  title,
  count,
  open,
  children,
}: {
  title: string;
  count: number;
  open: boolean;
  children: ReactNode;
}) {
  return (
    <section className="panel-section compare-group" aria-label={title}>
      <details className="compare-details" open={open}>
        <summary className="compare-details__summary">
          <span>{title}</span>
          <span className="job-log__count">{count}</span>
        </summary>
        {count === 0 ? (
          <p className="hint">Нет элементов в этой группе.</p>
        ) : (
          <ul className="compare-list">{children}</ul>
        )}
      </details>
    </section>
  );
}

// Re-exported for tests that simulate relative "finished" labels.
export function compareJobWhen(job: CrawlJob): string {
  return relativeTime(job.finished_at ?? job.created_at);
}
