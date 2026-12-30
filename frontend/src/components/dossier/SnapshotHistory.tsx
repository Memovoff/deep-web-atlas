import { useCallback, useEffect, useState } from 'react';
import { ChevronDown, History, LoaderCircle, RefreshCw, TriangleAlert } from 'lucide-react';
import type { PageSnapshot } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import {
  availabilityLabel,
  freshnessLabel,
  snapshotOutcomeLabel,
} from '../../lib/labels';
import { formatDateTime, relativeTime, shortUrl, truncateText } from '../../lib/format';
import { Badge, MetaRow, type BadgeTone } from '../ui';

const OUTCOME_TONE: Record<string, BadgeTone> = {
  fetched: 'confirmed',
  not_modified: 'muted',
  error: 'rejected',
  skipped: 'unverified',
};

function snapshotTone(snapshot: PageSnapshot): BadgeTone {
  if (snapshot.availability_status === 'not_found' || snapshot.availability_status === 'gone') {
    return 'rejected';
  }
  return OUTCOME_TONE[snapshot.outcome] ?? 'muted';
}

function metaBool(meta: Record<string, unknown>, key: string): boolean {
  return meta[key] === true;
}

/**
 * Immutable page snapshot timeline for a local research node. Failed checks
 * (403/429/5xx/timeouts) are kept as observations, never as "page removed".
 */
export function SnapshotHistory({ nodeId }: { nodeId: string }) {
  const { fetchNodeHistory, fetchSnapshot, workspaceId } = useAtlas();
  const [snapshots, setSnapshots] = useState<PageSnapshot[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, PageSnapshot>>({});
  const [detailLoading, setDetailLoading] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await fetchNodeHistory(nodeId, 50);
      setSnapshots(response.snapshots);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось загрузить историю снимков');
    } finally {
      setLoading(false);
    }
  }, [fetchNodeHistory, nodeId]);

  useEffect(() => {
    setSnapshots(null);
    setOpenId(null);
    setDetails({});
    setDetailError(null);
    void load();
  }, [load, workspaceId]);

  const toggle = async (snapshotId: string) => {
    if (openId === snapshotId) {
      setOpenId(null);
      return;
    }
    setOpenId(snapshotId);
    setDetailError(null);
    if (details[snapshotId]) return;
    setDetailLoading(snapshotId);
    try {
      const full = await fetchSnapshot(snapshotId);
      setDetails((current) => ({ ...current, [snapshotId]: full }));
    } catch (err) {
      setDetailError(err instanceof Error ? err.message : 'Не удалось загрузить снимок');
    } finally {
      setDetailLoading(null);
    }
  };

  return (
    <section className="dossier-section" aria-labelledby="snapshot-history-title">
      <div className="section-head">
        <h3 className="section-title" id="snapshot-history-title">
          История снимков
        </h3>
        <div className="section-head__actions">
          {snapshots && <span className="section-note">{snapshots.length}</span>}
          <button
            type="button"
            className="iconbtn iconbtn--xs"
            onClick={() => void load()}
            disabled={loading}
            aria-label="Обновить историю снимков"
            title="Обновить историю снимков"
          >
            <RefreshCw size={13} aria-hidden="true" />
          </button>
        </div>
      </div>
      <p className="hint">
        Неизменяемые наблюдения страницы в этом исследовании. 404/410 — подтверждение удаления;
        403, 429, 5xx, таймауты и robots.txt — только неудачная проверка, а не удаление.
      </p>

      {loading && !snapshots && (
        <p className="hint" role="status">
          <LoaderCircle size={14} className="spin" aria-hidden="true" /> Загружаем снимки…
        </p>
      )}
      {error && (
        <p className="form-error" role="alert">
          <TriangleAlert size={14} aria-hidden="true" /> {error}{' '}
          <button type="button" className="link-btn" onClick={() => void load()}>
            Повторить
          </button>
        </p>
      )}
      {snapshots && snapshots.length === 0 && !error && (
        <p className="hint">
          <History size={14} aria-hidden="true" /> Снимков пока нет: они появятся после обхода этой
          страницы.
        </p>
      )}

      {snapshots && snapshots.length > 0 && (
        <ol className="snapshot-list">
          {snapshots.map((snapshot) => {
            const expanded = openId === snapshot.id;
            const detail = details[snapshot.id];
            const changed = metaBool(snapshot.meta, 'content_changed');
            const inherited = snapshot.outcome === 'not_modified';
            return (
              <li key={snapshot.id} className="snapshot-item">
                <button
                  type="button"
                  className="snapshot-row"
                  aria-expanded={expanded}
                  aria-controls={`snapshot-detail-${snapshot.id}`}
                  onClick={() => void toggle(snapshot.id)}
                >
                  <ChevronDown
                    size={13}
                    className={`snapshot-row__chevron ${expanded ? 'is-open' : ''}`}
                    aria-hidden="true"
                  />
                  <span className="snapshot-row__when" title={formatDateTime(snapshot.fetched_at)}>
                    {formatDateTime(snapshot.fetched_at)}
                    <small>{relativeTime(snapshot.fetched_at)}</small>
                  </span>
                  <span className="snapshot-row__badges">
                    <Badge tone={snapshotTone(snapshot)}>
                      {snapshotOutcomeLabel(snapshot.outcome)}
                    </Badge>
                    <Badge tone="muted">{availabilityLabel(snapshot.availability_status)}</Badge>
                    {changed && <Badge tone="accent">содержимое изменилось</Badge>}
                    {inherited && <Badge tone="muted">текст из прошлого снимка</Badge>}
                  </span>
                  <span className="snapshot-row__facts">
                    {typeof snapshot.http_status === 'number' ? `HTTP ${snapshot.http_status} · ` : ''}
                    {snapshot.word_count} слов · ссылок {snapshot.links_count}
                    {snapshot.error_code ? ` · ${snapshot.error_code}` : ''}
                  </span>
                </button>

                {expanded && (
                  <div className="snapshot-detail" id={`snapshot-detail-${snapshot.id}`}>
                    <dl className="meta-grid">
                      <MetaRow label="Свежесть">{freshnessLabel(snapshot.freshness_status)}</MetaRow>
                      <MetaRow label="URL проверки">
                        <span className="mono" title={snapshot.requested_url}>
                          {shortUrl(snapshot.requested_url, 48)}
                        </span>
                      </MetaRow>
                      {snapshot.final_url !== snapshot.requested_url && (
                        <MetaRow label="Итоговый URL">
                          <span className="mono" title={snapshot.final_url}>
                            {shortUrl(snapshot.final_url, 48)}
                          </span>
                        </MetaRow>
                      )}
                      {snapshot.content_hash && (
                        <MetaRow label="Хеш содержимого">
                          <span className="mono">{snapshot.content_hash.slice(0, 16)}</span>
                        </MetaRow>
                      )}
                      {snapshot.etag && (
                        <MetaRow label="ETag">
                          <span className="mono">{snapshot.etag}</span>
                        </MetaRow>
                      )}
                      {snapshot.last_modified && (
                        <MetaRow label="Last-Modified">
                          <span className="mono">{snapshot.last_modified}</span>
                        </MetaRow>
                      )}
                      {typeof snapshot.meta.task_outcome === 'string' && (
                        <MetaRow label="Исход задачи">{snapshot.meta.task_outcome}</MetaRow>
                      )}
                    </dl>

                    {detailLoading === snapshot.id && (
                      <p className="hint" role="status">
                        <LoaderCircle size={14} className="spin" aria-hidden="true" /> Загружаем
                        снимок…
                      </p>
                    )}
                    {detailError && openId === snapshot.id && (
                      <p className="form-error" role="alert">
                        {detailError}
                      </p>
                    )}
                    {detail && openId === snapshot.id && (
                      <>
                        {detail.text_excerpt ? (
                          <blockquote className="excerpt excerpt--sm">
                            {truncateText(detail.text_excerpt, 700)}
                          </blockquote>
                        ) : (
                          <p className="hint">
                            {detail.outcome === 'error'
                              ? 'Текста нет: проверка страницы завершилась ошибкой.'
                              : 'Текст в снимке не сохранён.'}
                          </p>
                        )}
                        {detail.links && detail.links.length > 0 && (
                          <details className="snapshot-links">
                            <summary>Ссылки снимка ({detail.links.length})</summary>
                            <ul className="snapshot-links__list">
                              {detail.links.slice(0, 20).map((link) => (
                                <li key={link.id}>
                                  <span className="mono">{shortUrl(link.normalized_url, 48)}</span>
                                  {link.target_title ? ` — ${link.target_title}` : ''}
                                  {link.is_external ? ' · внешняя' : ''}
                                </li>
                              ))}
                            </ul>
                            {detail.links.length > 20 && (
                              <p className="fine-print">
                                Показаны первые 20 из {detail.links.length}.
                              </p>
                            )}
                          </details>
                        )}
                      </>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
