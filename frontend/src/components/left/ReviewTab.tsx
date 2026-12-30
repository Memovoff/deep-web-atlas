import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  Check,
  CheckCheck,
  ExternalLink,
  LoaderCircle,
  MessageSquarePlus,
  RefreshCw,
  ShieldAlert,
  TriangleAlert,
  X,
} from 'lucide-react';
import type {
  EdgeType,
  ReviewQueueItem,
  ReviewQueueQuery,
  ReviewQueueResponse,
  VerificationStatus,
} from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import {
  EDGE_TYPES,
  METHOD_LABELS,
  STATUS_LABELS,
  edgeTypeLabel,
  methodLabel,
  availabilityLabel,
  freshnessLabel,
  snapshotOutcomeLabel,
  staleReasonLabel,
  statusLabel,
} from '../../lib/labels';
import {
  formatConfidence,
  formatDateTime,
  relativeTime,
  shortTitle,
  shortUrl,
} from '../../lib/format';
import { Badge } from '../ui';

const DEFAULT_STATUS = 'unverified,hypothesis';
const STATUS_OPTIONS: { value: string; label: string }[] = [
  { value: DEFAULT_STATUS, label: 'Не проверенные и гипотезы' },
  { value: 'unverified', label: 'Только не проверенные' },
  { value: 'hypothesis', label: 'Только гипотезы' },
  { value: 'confirmed', label: 'Только подтверждённые' },
  { value: 'rejected', label: 'Только отклонённые' },
  { value: 'all', label: 'Все статусы' },
];
const BATCH_STATUSES: VerificationStatus[] = ['confirmed', 'unverified', 'hypothesis', 'rejected'];
const METHOD_OPTIONS = Object.keys(METHOD_LABELS);
const EVIDENCE_QUALITY_LABELS: Record<string, string> = {
  complete: 'цитата и URL',
  weak: 'слабое доказательство',
  hypothesis: 'гипотеза',
};

interface FilterState {
  status: string;
  type: string;
  method: string;
  minConfidence: string;
  maxConfidence: string;
  dateFrom: string;
  dateTo: string;
  hasEvidence: string;
  staleOnly: boolean;
}

const EMPTY_FILTERS: FilterState = {
  status: DEFAULT_STATUS,
  type: '',
  method: '',
  minConfidence: '',
  maxConfidence: '',
  dateFrom: '',
  dateTo: '',
  hasEvidence: '',
  staleOnly: false,
};

function buildQuery(filters: FilterState): { query?: ReviewQueueQuery; error?: string } {
  const query: ReviewQueueQuery = { limit: 200 };
  if (filters.status !== DEFAULT_STATUS) query.status = filters.status;
  if (filters.type) query.type = filters.type as EdgeType;
  if (filters.method) query.method = filters.method;
  const minRaw = filters.minConfidence.trim();
  const maxRaw = filters.maxConfidence.trim();
  const min = minRaw === '' ? undefined : Number(minRaw);
  const max = maxRaw === '' ? undefined : Number(maxRaw);
  if (min !== undefined && (!Number.isFinite(min) || min < 0 || min > 1)) {
    return { error: 'Минимальная уверенность — число от 0 до 1.' };
  }
  if (max !== undefined && (!Number.isFinite(max) || max < 0 || max > 1)) {
    return { error: 'Максимальная уверенность — число от 0 до 1.' };
  }
  if (min !== undefined && max !== undefined && min > max) {
    return { error: 'Минимальная уверенность не может быть больше максимальной.' };
  }
  if (filters.dateFrom && filters.dateTo && filters.dateFrom > filters.dateTo) {
    return { error: 'Дата «с» не может быть позже даты «по».' };
  }
  if (min !== undefined) query.minConfidence = min;
  if (max !== undefined) query.maxConfidence = max;
  if (filters.dateFrom) query.dateFrom = filters.dateFrom;
  if (filters.dateTo) query.dateTo = filters.dateTo;
  if (filters.hasEvidence === 'yes') query.hasEvidence = true;
  if (filters.hasEvidence === 'no') query.hasEvidence = false;
  if (filters.staleOnly) query.staleOnly = true;
  return { query };
}

/** Evidence review queue: filters, stale observations, batch actions and audit hints. */
export function ReviewTab() {
  const {
    mode,
    workspaceId,
    workspace,
    fetchReviewQueue,
    submitReviewBatch,
    selectEdge,
    notify,
  } = useAtlas();

  const [draft, setDraft] = useState<FilterState>(EMPTY_FILTERS);
  const [applied, setApplied] = useState<FilterState>(EMPTY_FILTERS);
  const [filterError, setFilterError] = useState<string | null>(null);
  const [data, setData] = useState<ReviewQueueResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [comment, setComment] = useState('');
  const [batchStatus, setBatchStatus] = useState<VerificationStatus>('unverified');
  const [busy, setBusy] = useState<string | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const seqRef = useRef(0);

  const isDemo = Boolean(workspace?.is_demo);
  const canReview = mode === 'local' && Boolean(workspace) && !isDemo;

  const load = useCallback(async () => {
    if (mode !== 'local' || !workspaceId) return;
    const built = buildQuery(applied);
    if (built.error || !built.query) {
      setFilterError(built.error ?? 'Проверьте фильтры');
      return;
    }
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await fetchReviewQueue(built.query);
      if (seq !== seqRef.current) return;
      setData(result);
      setSelected((current) => {
        const ids = new Set(result.items.map((item) => item.edge_id));
        const next = new Set<string>();
        for (const id of current) if (ids.has(id)) next.add(id);
        return next;
      });
    } catch (err) {
      if (seq !== seqRef.current) return;
      setError(err instanceof Error ? err.message : 'Не удалось загрузить очередь проверки');
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [applied, fetchReviewQueue, mode, workspaceId]);

  useEffect(() => {
    setData(null);
    setSelected(new Set());
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setFilterError(null);
    setBatchError(null);
    setComment('');
  }, [workspaceId, mode]);

  useEffect(() => {
    void load();
  }, [load, reloadNonce]);

  const applyFilters = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const built = buildQuery(draft);
    if (built.error) {
      setFilterError(built.error);
      return;
    }
    setFilterError(null);
    setApplied({ ...draft });
  };

  const resetFilters = () => {
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setFilterError(null);
  };

  const items = data?.items ?? [];
  const selectedCount = selected.size;
  const allSelected = items.length > 0 && items.every((item) => selected.has(item.edge_id));

  const toggleAll = () => {
    if (allSelected) {
      setSelected(new Set());
    } else {
      setSelected(new Set(items.map((item) => item.edge_id)));
    }
  };

  const toggleOne = (edgeId: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(edgeId)) next.delete(edgeId);
      else next.add(edgeId);
      return next;
    });
  };

  const runBatch = async (
    label: string,
    payload:
      | { action: 'confirm' | 'reject' | 'comment'; comment?: string }
      | { status: VerificationStatus; comment?: string },
  ) => {
    if (!canReview || busy || selectedCount === 0) return;
    const trimmed = comment.trim();
    if ('action' in payload && payload.action === 'comment' && !trimmed) {
      setBatchError('Введите комментарий для пакетной пометки.');
      return;
    }
    setBusy(label);
    setBatchError(null);
    try {
      const edgeIds = items
        .filter((item) => selected.has(item.edge_id))
        .map((item) => item.edge_id);
      const result = await submitReviewBatch({
        edge_ids: edgeIds.length ? edgeIds : Array.from(selected),
        ...payload,
        ...(trimmed ? { comment: trimmed } : {}),
      });
      notify(
        result.status
          ? `Пакетная проверка: ${result.count} связ. → «${statusLabel(result.status)}».`
          : `Комментарий добавлен к ${result.count} связ.`,
        'success',
      );
      setSelected(new Set());
      setComment('');
      setReloadNonce((value) => value + 1);
    } catch (err) {
      setBatchError(err instanceof Error ? err.message : 'Пакетная операция не выполнена');
    } finally {
      setBusy(null);
    }
  };

  const summary = useMemo(() => {
    if (!data) return null;
    const stale = data.items.filter((item) => item.stale_observation).length;
    const weak = data.items.filter((item) => item.evidence_quality !== 'complete').length;
    return { stale, weak };
  }, [data]);

  if (mode !== 'local') {
    return (
      <section className="panel-section" aria-labelledby="review-global-title">
        <div className="section-head">
          <h3 className="section-title" id="review-global-title">
            Очередь проверки
          </h3>
        </div>
        <p className="hint">
          Очередь проверки доказательств доступна в локальном исследовании: откройте его из вкладки
          «Исследования».
        </p>
      </section>
    );
  }

  return (
    <div className="stack review">
      <section className="panel-section" aria-labelledby="review-title">
        <div className="section-head">
          <h3 className="section-title" id="review-title">
            Очередь проверки
          </h3>
          <div className="section-head__actions">
            {data && <span className="section-note">{data.count}</span>}
            <button
              type="button"
              className="iconbtn iconbtn--xs"
              onClick={() => setReloadNonce((value) => value + 1)}
              disabled={loading}
              aria-label="Обновить очередь проверки"
              title="Обновить очередь"
            >
              <RefreshCw size={13} aria-hidden="true" />
            </button>
          </div>
        </div>
        <p className="hint">
          Связи, ожидающие ручной проверки. Устаревшие наблюдения (источник изменился или стал
          недоступен после обнаружения связи) показываются первыми. Пакетная операция атомарна: либо
          применяются все выбранные связи, либо ни одна.
        </p>
        {isDemo && (
          <p className="notice notice--demo">
            Демо-набор доступен только для чтения: просмотр очереди открыт, пакетные действия
            отключены.
          </p>
        )}
        {summary && (
          <p className="fine-print">
            Всего в выборке: {data?.count ?? 0} · устаревших наблюдений: {summary.stale} · без полной
            цитаты: {summary.weak}
          </p>
        )}
      </section>

      <section className="panel-section" aria-labelledby="review-filters-title">
        <div className="section-head">
          <h4 className="section-title section-title--sm" id="review-filters-title">
            Фильтры очереди
          </h4>
        </div>
        <form className="stack stack--sm" onSubmit={applyFilters} noValidate>
          <div className="field">
            <label htmlFor="review-status">Статусы связей</label>
            <select
              id="review-status"
              className="input"
              value={draft.status}
              onChange={(event) => setDraft({ ...draft, status: event.target.value })}
            >
              {STATUS_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="review-type">Тип связи</label>
              <select
                id="review-type"
                className="input"
                value={draft.type}
                onChange={(event) => setDraft({ ...draft, type: event.target.value })}
              >
                <option value="">Любой</option>
                {EDGE_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {edgeTypeLabel(type)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="review-method">Метод</label>
              <select
                id="review-method"
                className="input"
                value={draft.method}
                onChange={(event) => setDraft({ ...draft, method: event.target.value })}
              >
                <option value="">Любой</option>
                {METHOD_OPTIONS.map((method) => (
                  <option key={method} value={method}>
                    {methodLabel(method)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="review-min-conf">Уверенность от</label>
              <input
                id="review-min-conf"
                type="number"
                className="input input--mono"
                min={0}
                max={1}
                step={0.05}
                placeholder="0"
                value={draft.minConfidence}
                onChange={(event) => setDraft({ ...draft, minConfidence: event.target.value })}
              />
            </div>
            <div className="field">
              <label htmlFor="review-max-conf">до</label>
              <input
                id="review-max-conf"
                type="number"
                className="input input--mono"
                min={0}
                max={1}
                step={0.05}
                placeholder="1"
                value={draft.maxConfidence}
                onChange={(event) => setDraft({ ...draft, maxConfidence: event.target.value })}
              />
            </div>
          </div>
          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="review-date-from">Обнаружено с</label>
              <input
                id="review-date-from"
                type="date"
                className="input"
                value={draft.dateFrom}
                onChange={(event) => setDraft({ ...draft, dateFrom: event.target.value })}
              />
            </div>
            <div className="field">
              <label htmlFor="review-date-to">по</label>
              <input
                id="review-date-to"
                type="date"
                className="input"
                value={draft.dateTo}
                onChange={(event) => setDraft({ ...draft, dateTo: event.target.value })}
              />
            </div>
          </div>
          <div className="field">
            <label htmlFor="review-evidence">Наличие цитаты-доказательства</label>
            <select
              id="review-evidence"
              className="input"
              value={draft.hasEvidence}
              onChange={(event) => setDraft({ ...draft, hasEvidence: event.target.value })}
            >
              <option value="">Не важно</option>
              <option value="yes">Есть цитата и URL</option>
              <option value="no">Цитаты нет</option>
            </select>
          </div>
          <label className="check">
            <input
              type="checkbox"
              checked={draft.staleOnly}
              onChange={(event) => setDraft({ ...draft, staleOnly: event.target.checked })}
            />
            <span>
              Только устаревшие наблюдения
              <small>Источник изменился или вернул 404/410 после обнаружения связи.</small>
            </span>
          </label>
          {filterError && (
            <p className="form-error" role="alert">
              <TriangleAlert size={14} aria-hidden="true" /> {filterError}
            </p>
          )}
          <div className="btn-row">
            <button type="submit" className="btn btn--primary btn--sm" disabled={loading}>
              Применить фильтры
            </button>
            <button type="button" className="btn btn--sm" onClick={resetFilters}>
              Сбросить
            </button>
          </div>
        </form>
      </section>

      <section className="panel-section" aria-labelledby="review-batch-title">
        <div className="section-head">
          <h4 className="section-title section-title--sm" id="review-batch-title">
            Пакетная проверка
          </h4>
          <span className="section-note">выбрано {selectedCount}</span>
        </div>
        <div className="review-batch">
          <div className="review-batch__select">
            <label className="check">
              <input
                type="checkbox"
                checked={allSelected}
                onChange={toggleAll}
                disabled={!items.length}
              />
              <span>Выбрать все в выборке ({items.length})</span>
            </label>
          </div>
          <div className="field">
            <label htmlFor="review-batch-comment">
              Комментарий к проверке <span className="label-optional">до 1000 символов</span>
            </label>
            <textarea
              id="review-batch-comment"
              className="input textarea"
              rows={2}
              maxLength={1000}
              placeholder="Что проверено и где"
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              disabled={!canReview || busy !== null}
            />
          </div>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn--primary btn--sm"
              onClick={() => void runBatch('confirm', { action: 'confirm' })}
              disabled={!canReview || busy !== null || selectedCount === 0}
              title="Подтвердить выбранные связи"
            >
              {busy === 'confirm' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <CheckCheck size={14} aria-hidden="true" />
              )}
              Подтвердить выбранные
            </button>
            <button
              type="button"
              className="btn btn--sm btn--danger-ghost"
              onClick={() => void runBatch('reject', { action: 'reject' })}
              disabled={!canReview || busy !== null || selectedCount === 0}
              title="Отклонить выбранные связи"
            >
              {busy === 'reject' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <X size={14} aria-hidden="true" />
              )}
              Отклонить выбранные
            </button>
          </div>
          <div className="inline-form">
            <label className="sr-only" htmlFor="review-batch-status">
              Новый статус для выбранных связей
            </label>
            <select
              id="review-batch-status"
              className="input input--sm"
              value={batchStatus}
              onChange={(event) => setBatchStatus(event.target.value as VerificationStatus)}
              disabled={!canReview || busy !== null}
            >
              {BATCH_STATUSES.map((status) => (
                <option key={status} value={status}>
                  {STATUS_LABELS[status]}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => void runBatch('status', { status: batchStatus })}
              disabled={!canReview || busy !== null || selectedCount === 0}
              title="Установить выбранный статус без изменения статуса по умолчанию"
            >
              {busy === 'status' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <Check size={14} aria-hidden="true" />
              )}
              Применить статус
            </button>
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => void runBatch('comment', { action: 'comment' })}
              disabled={!canReview || busy !== null || selectedCount === 0 || !comment.trim()}
              title="Добавить комментарий, не меняя статус связей"
            >
              {busy === 'comment' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <MessageSquarePlus size={14} aria-hidden="true" />
              )}
              Комментарий
            </button>
          </div>
          {batchError && (
            <p className="form-error" role="alert">
              <TriangleAlert size={14} aria-hidden="true" /> {batchError}
            </p>
          )}
          <p className="hint">
            «Комментарий» не меняет статус связей. История каждой проверки сохраняется в досье связи;
            исходное происхождение AI-гипотез не перезаписывается.
          </p>
        </div>
      </section>

      <section className="panel-section" aria-labelledby="review-list-title">
        <div className="section-head">
          <h4 className="section-title section-title--sm" id="review-list-title">
            Связи в очереди
          </h4>
          {loading && <LoaderCircle size={14} className="spin" aria-label="Загружаем очередь" />}
        </div>

        {error && (
          <p className="form-error" role="alert">
            <TriangleAlert size={14} aria-hidden="true" /> {error}{' '}
            <button type="button" className="link-btn" onClick={() => setReloadNonce((value) => value + 1)}>
              Повторить
            </button>
          </p>
        )}

        {!data && loading && !error && (
          <div className="index-list" aria-hidden="true">
            <span className="skeleton-line" />
            <span className="skeleton-line" />
            <span className="skeleton-line skeleton-line--short" />
          </div>
        )}

        {data && items.length === 0 && !loading && !error && (
          <p className="hint">
            В очереди нет связей по выбранным фильтрам. Это не означает, что все связи проверены:
            измените статусы или сбросьте фильтры.
          </p>
        )}

        {items.length > 0 && (
          <ul className="review-list">
            {items.map((item) => (
              <ReviewRow
                key={item.edge_id}
                item={item}
                checked={selected.has(item.edge_id)}
                onToggle={() => toggleOne(item.edge_id)}
                onOpen={() => selectEdge(item.edge)}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ReviewRow({
  item,
  checked,
  onToggle,
  onOpen,
}: {
  item: ReviewQueueItem;
  checked: boolean;
  onToggle: () => void;
  onOpen: () => void;
}) {
  const edge = item.edge;
  const fromTitle = item.from_node?.title ?? item.from_title ?? '—';
  const toTitle = item.to_node?.title ?? item.to_title ?? '—';
  const checkboxId = `review-edge-${edge.id}`;
  return (
    <li className={`review-item ${item.stale_observation ? 'is-stale' : ''}`}>
      <div className="review-item__head">
        <input
          id={checkboxId}
          type="checkbox"
          checked={checked}
          onChange={onToggle}
          aria-label={`Выбрать связь: ${shortTitle(fromTitle, 30)} → ${shortTitle(toTitle, 30)}`}
        />
        <label htmlFor={checkboxId} className="review-item__endpoints">
          <b>{shortTitle(fromTitle, 36)}</b>
          <span aria-hidden="true"> → </span>
          <b>{shortTitle(toTitle, 36)}</b>
        </label>
        <Badge tone={edge.verification_status}>{statusLabel(edge.verification_status)}</Badge>
      </div>
      <p className="review-item__meta">
        {edgeTypeLabel(edge.type)} · {methodLabel(edge.detection_method)} · уверенность{' '}
        {formatConfidence(edge.confidence)} · {formatDateTime(edge.discovered_at)} ·{' '}
        {EVIDENCE_QUALITY_LABELS[item.evidence_quality] ?? item.evidence_quality}
      </p>
      {edge.evidence_snippet ? (
        <blockquote className="excerpt excerpt--sm">{edge.evidence_snippet}</blockquote>
      ) : (
        <p className="hint">Цитата-доказательство не сохранена — проверьте первоисточник вручную.</p>
      )}
      <p className="review-item__source">
        <a
          className="url-row__link"
          href={edge.evidence_url}
          target="_blank"
          rel="noreferrer noopener"
          title={edge.evidence_url}
        >
          {shortUrl(edge.evidence_url, 48)}
          <ExternalLink size={11} aria-hidden="true" />
        </a>
      </p>
      {item.stale_observation && (
        <p className="review-item__stale" role="note">
          <ShieldAlert size={13} aria-hidden="true" /> Наблюдение устарело:{' '}
          {staleReasonLabel(item.stale_reason)}
        </p>
      )}
      {item.observation && (
        <p className="review-item__observation">
          Последний снимок: {formatDateTime(item.observation.fetched_at)} (
          {relativeTime(item.observation.fetched_at)}) ·{' '}
          {snapshotOutcomeLabel(item.observation.outcome)} ·{' '}
          {availabilityLabel(item.observation.availability_status)} · свежесть:{' '}
          {freshnessLabel(item.observation.freshness_status)}
          {item.observation.content_changed ? ' · содержимое изменилось' : ''}
        </p>
      )}
      {item.last_review_event && (
        <p className="fine-print">
          Последняя проверка: {formatDateTime(item.last_review_event.created_at)} ·{' '}
          {item.last_review_event.comment ? `«${item.last_review_event.comment}»` : 'без комментария'}
        </p>
      )}
      <div className="btn-row">
        <button
          type="button"
          className="btn btn--sm"
          onClick={onOpen}
          title="Открыть досье связи с провенансом и историей проверок"
        >
          Открыть досье
        </button>
      </div>
    </li>
  );
}
