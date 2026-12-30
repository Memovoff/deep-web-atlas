import { useState } from 'react';
import { Check, ExternalLink, LoaderCircle, TriangleAlert } from 'lucide-react';
import type { EdgeDetail, VerificationStatus } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import {
  EDGE_STYLE_HINTS,
  EDGE_STYLE_LABELS,
  edgeTypeLabel,
  methodLabel,
  reviewActionLabel,
  statusLabel,
} from '../../lib/labels';
import { formatConfidence, formatDate, formatDateTime, relativeTime, shortUrl } from '../../lib/format';
import { Badge, CopyButton, EdgeStroke, MetaRow, StatusBadge } from '../ui';

const STATUSES: VerificationStatus[] = ['confirmed', 'unverified', 'hypothesis', 'rejected'];

interface HistoryEntry {
  from?: string;
  to?: string;
  at?: string;
  note?: string | null;
}

/**
 * Edge dossier: provenance first (URL, quote, method, date, confidence), then
 * human verification. Real links and semantic/hypothesis edges are labelled explicitly.
 */
export function EdgeDossier({ detail }: { detail: EdgeDetail }) {
  const { verifyEdge, selectNode } = useAtlas();
  const edge = detail.edge;
  const from = detail.from;
  const to = detail.to;
  const workspace = detail.workspace;
  const canVerify = Boolean(workspace && !workspace.is_demo);
  const isDemo = Boolean(workspace?.is_demo || edge.is_demo);

  const [note, setNote] = useState('');
  const [busy, setBusy] = useState<VerificationStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const meta = (edge.meta ?? {}) as Record<string, unknown>;
  const reviewEvents = detail.review_events ?? [];
  const history: HistoryEntry[] = Array.isArray(meta.verification_history)
    ? (meta.verification_history as HistoryEntry[])
    : [];
  const confirmations = detail.evidence.length
    ? detail.evidence
    : [
        {
          edge_id: edge.id,
          evidence_url: edge.evidence_url,
          evidence_snippet: edge.evidence_snippet,
          detection_method: edge.detection_method,
          confidence: edge.confidence,
          verification_status: edge.verification_status,
          discovered_at: edge.discovered_at,
        },
      ];

  const changeStatus = async (status: VerificationStatus) => {
    if (status === edge.verification_status || busy) return;
    setBusy(status);
    setError(null);
    try {
      await verifyEdge(edge.id, status, note.trim() || null);
      setNote('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось изменить статус связи');
    } finally {
      setBusy(null);
    }
  };

  return (
    <article className="dossier" aria-labelledby="dossier-title">
      <header className="dossier__header">
        <div className="dossier__eyebrow-row">
          <span className="dossier__type">
            <EdgeStroke style={edge.style} width={34} />
            {EDGE_STYLE_LABELS[edge.style] ?? edge.style}
          </span>
          <StatusBadge status={edge.verification_status} />
          {edge.is_real_link ? (
            <Badge tone="confirmed">реальная гиперссылка</Badge>
          ) : (
            <Badge tone="muted">не гиперссылка</Badge>
          )}
          {isDemo && <Badge tone="demo">демо</Badge>}
        </div>
        <h2 className="dossier__title dossier__title--edge" id="dossier-title">
          {edgeTypeLabel(edge.type)}
        </h2>
        <p className="edge-endpoints">
          <button
            type="button"
            className="link-btn"
            onClick={() => selectNode(from.id)}
            title="Открыть объект-источник связи"
          >
            {from.title}
          </button>
          <span className="edge-endpoints__arrow" aria-label="направление связи">
            →
          </span>
          <button
            type="button"
            className="link-btn"
            onClick={() => selectNode(to.id)}
            title="Открыть объект-цель связи"
          >
            {to.title}
          </button>
        </p>
      </header>

      {isDemo && (
        <p className="notice notice--demo">
          Демо-набор доступен только для чтения: статус проверки менять нельзя.
        </p>
      )}

      <section className="dossier-section" aria-labelledby="provenance-title">
        <div className="section-head">
          <h3 className="section-title" id="provenance-title">
            Источник и доказательство
          </h3>
          <span className="section-note">провенанс</span>
        </div>

        <div className="provenance">
          <p className="eyebrow">Первоисточник связи</p>
          <div className="url-row">
            <a
              className="url-row__link"
              href={edge.evidence_url}
              target="_blank"
              rel="noreferrer noopener"
              title={`Открыть первоисточник: ${edge.evidence_url}`}
            >
              {shortUrl(edge.evidence_url, 56)}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
            <CopyButton text={edge.evidence_url} label="Скопировать URL источника" />
          </div>
          {edge.evidence_snippet ? (
            <blockquote className="excerpt excerpt--evidence">{edge.evidence_snippet}</blockquote>
          ) : (
            <p className="hint">
              Цитата не сохранена — откройте первоисточник и проверьте основание связи вручную.
            </p>
          )}
          <p className="hint">{EDGE_STYLE_HINTS[edge.style]}</p>
        </div>

        <dl className="meta-grid">
          <MetaRow label="Тип связи">
            {edgeTypeLabel(edge.type)} <span className="mono meta-code">{edge.type}</span>
          </MetaRow>
          <MetaRow label="Метод обнаружения">
            {methodLabel(edge.detection_method)}{' '}
            <span className="mono meta-code">{edge.detection_method}</span>
          </MetaRow>
          <MetaRow label="Уверенность">
            <span className="confidence">
              {formatConfidence(edge.confidence)}
              <span className="meter" aria-hidden="true">
                <span style={{ width: `${Math.round(edge.confidence * 100)}%` }} />
              </span>
            </span>
          </MetaRow>
          <MetaRow label="Обнаружено">
            <span title={formatDateTime(edge.discovered_at)}>
              {formatDate(edge.discovered_at)} · {relativeTime(edge.discovered_at)}
            </span>
          </MetaRow>
          <MetaRow label="Рабочая область">
            {workspace ? (
              <>
                {workspace.title}
                {workspace.is_demo && <Badge tone="demo">демо</Badge>}
              </>
            ) : (
              '—'
            )}
          </MetaRow>
          <MetaRow label="Подтверждений">{confirmations.length}</MetaRow>
        </dl>

        {confirmations.length > 1 && (
          <div className="evidence-list">
            <p className="eyebrow">Все подтверждения ({confirmations.length})</p>
            <ol className="evidence-list__items">
              {confirmations.map((item, index) => (
                <li key={item.edge_id} className="evidence-item">
                  <div className="evidence-item__head">
                    <span className="evidence-item__num" aria-hidden="true">
                      {index + 1}
                    </span>
                    <a
                      className="evidence-item__url"
                      href={item.evidence_url}
                      target="_blank"
                      rel="noreferrer noopener"
                      title={item.evidence_url}
                    >
                      {shortUrl(item.evidence_url, 44)}
                    </a>
                    <span
                      className={`status-dot status-dot--${item.verification_status}`}
                      title={`Статус: ${statusLabel(item.verification_status)}`}
                      role="img"
                      aria-label={`Статус: ${statusLabel(item.verification_status)}`}
                    />
                  </div>
                  {item.evidence_snippet && (
                    <blockquote className="excerpt excerpt--sm">{item.evidence_snippet}</blockquote>
                  )}
                  <p className="fine-print">
                    {methodLabel(item.detection_method)} · уверенность{' '}
                    {formatConfidence(item.confidence)} · {formatDate(item.discovered_at)} ·{' '}
                    {statusLabel(item.verification_status)}
                  </p>
                </li>
              ))}
            </ol>
          </div>
        )}
      </section>

      <section className="dossier-section" aria-labelledby="verification-title">
        <div className="section-head">
          <h3 className="section-title" id="verification-title">
            Проверка связи
          </h3>
        </div>

        {canVerify ? (
          <>
            <div className="field">
              <label htmlFor="verify-note">
                Комментарий к проверке <span className="label-optional">необязательно</span>
              </label>
              <input
                id="verify-note"
                className="input"
                type="text"
                placeholder="Что именно вы проверили и где"
                value={note}
                onChange={(event) => setNote(event.target.value)}
                maxLength={500}
                disabled={busy !== null}
              />
            </div>
            <div className="status-options" role="group" aria-label="Статус проверки связи">
              {STATUSES.map((status) => {
                const current = edge.verification_status === status;
                return (
                  <button
                    key={status}
                    type="button"
                    className={`status-option status-option--${status} ${current ? 'is-current' : ''}`}
                    aria-pressed={current}
                    disabled={busy !== null || current}
                    onClick={() => void changeStatus(status)}
                    title={current ? 'Текущий статус' : `Отметить как «${statusLabel(status)}»`}
                  >
                    {current && <Check size={13} aria-hidden="true" />}
                    {busy === status && <LoaderCircle size={13} className="spin" aria-hidden="true" />}
                    {statusLabel(status)}
                  </button>
                );
              })}
            </div>
            {error && (
              <p className="form-error" role="alert">
                <TriangleAlert size={14} aria-hidden="true" /> {error}
              </p>
            )}
            <p className="hint">
              Статус меняется только вручную и фиксируется в истории проверок. «Гипотеза» не делает
              связь доказанной; «Отклонено» скрывает её с листа, пока не включён показ отклонённых.
            </p>
          </>
        ) : (
          <p className="hint">
            {isDemo
              ? 'Демо-набор доступен только для чтения — статус проверки менять нельзя.'
              : 'Связь не принадлежит редактируемой рабочей области — статус проверки менять нельзя.'}
          </p>
        )}

        {reviewEvents.length > 0 ? (
          <div className="history">
            <p className="eyebrow">История проверок ({reviewEvents.length})</p>
            <ol className="history__list">
              {[...reviewEvents].reverse().map((event) => (
                <li key={event.id} className="history__item">
                  <span className="history__flow">
                    {event.from_status
                      ? statusLabel(event.from_status)
                      : '—'}{' '}
                    →{' '}
                    {event.to_status ? statusLabel(event.to_status) : 'без смены статуса'}
                  </span>
                  <span className="history__at">{formatDateTime(event.created_at)}</span>
                  <span className="history__action">
                    {reviewActionLabel(event.action_type)}
                    {event.batch_id ? ` · пакет ${event.batch_id.slice(0, 8)}` : ''}
                  </span>
                  {event.comment && <span className="history__note">«{event.comment}»</span>}
                </li>
              ))}
            </ol>
          </div>
        ) : (
          history.length > 0 && (
            <div className="history">
              <p className="eyebrow">История проверок</p>
              <ol className="history__list">
                {[...history].reverse().map((item, index) => (
                  <li key={index} className="history__item">
                    <span className="history__flow">
                      {statusLabel(String(item.from ?? '—'))} → {statusLabel(String(item.to ?? '—'))}
                    </span>
                    <span className="history__at">{formatDateTime(item.at ?? null)}</span>
                    {item.note && <span className="history__note">«{item.note}»</span>}
                  </li>
                ))}
              </ol>
            </div>
          )
        )}
      </section>
    </article>
  );
}
