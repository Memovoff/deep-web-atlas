import { useState } from 'react';
import { LoaderCircle, Sparkles, TriangleAlert } from 'lucide-react';
import { api } from '../../api/client';
import type { AIAnalyzeResult, AIRelationsResult } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { edgeTypeLabel, statusLabel } from '../../lib/labels';
import { Badge, EdgeStroke } from '../ui';

type Busy = null | 'analyze' | 'analyzeSave' | 'relations' | 'apply';

interface AiSectionProps {
  nodeId: string;
  /** True when the research is editable (not the demo workspace) and the node belongs to it. */
  canEdit: boolean;
  /** Explanation shown when edits are not allowed. */
  readOnlyReason?: string;
}

/**
 * Optional AI layer. Everything here is a draft or a hypothesis: AI never creates
 * real links, never invents URLs (the backend strips unknown ones) and never
 * blocks the rest of the interface when it is not configured.
 */
export function AiSection({ nodeId, canEdit, readOnlyReason }: AiSectionProps) {
  const { system, workspaceId, notify, refreshGraph, reloadDetail, selectNode } = useAtlas();
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState<AIAnalyzeResult | null>(null);
  const [relations, setRelations] = useState<AIRelationsResult | null>(null);

  const ai = system?.ai;
  if (!ai) return null;

  if (!ai.configured) {
    return (
      <section className="dossier-section ai-block" aria-labelledby={`ai-off-${nodeId}`}>
        <div className="section-head">
          <h3 className="section-title" id={`ai-off-${nodeId}`}>
            <Sparkles size={15} aria-hidden="true" /> AI-анализ
          </h3>
          <Badge tone="muted">выключен</Badge>
        </div>
        <p className="hint">{ai.notice}</p>
        <p className="fine-print">
          Необязательный слой: чтобы включить, задайте модель и ключ{' '}
          <span className="mono">{ai.api_key_env}</span> в <span className="mono">.env</span> (любой
          OpenAI-совместимый провайдер) и перезапустите backend. Без ключа поиск, обход, граф, заметки
          и экспорт работают полностью.
        </p>
      </section>
    );
  }

  const analyze = async (saveNote: boolean) => {
    if (!workspaceId) return;
    setBusy(saveNote ? 'analyzeSave' : 'analyze');
    setError(null);
    try {
      const result = await api.aiAnalyze({
        workspace_id: workspaceId,
        node_id: nodeId,
        save_note: saveNote,
      });
      setAnalysis(result);
      if (result.saved_note_id) {
        notify('AI-черновик сохранён в заметки к объекту. Это черновик — проверьте его.', 'success');
        reloadDetail();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'AI-анализ недоступен');
    } finally {
      setBusy(null);
    }
  };

  const suggestRelations = async () => {
    if (!workspaceId) return;
    setBusy('relations');
    setError(null);
    try {
      const result = await api.aiRelations({
        workspace_id: workspaceId,
        node_id: nodeId,
        apply: false,
      });
      setRelations(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'AI-анализ связей недоступен');
    } finally {
      setBusy(null);
    }
  };

  const applyRelations = async () => {
    if (!workspaceId) return;
    setBusy('apply');
    setError(null);
    try {
      const result = await api.aiRelations({
        workspace_id: workspaceId,
        node_id: nodeId,
        apply: true,
      });
      setRelations(result);
      notify(
        `Применено гипотез: ${result.applied_count ?? 0}, создано новых связей: ${result.created_count ?? 0}. Все они помечены как гипотезы.`,
        'success',
      );
      refreshGraph();
      reloadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось применить гипотезы');
    } finally {
      setBusy(null);
    }
  };

  const pendingSuggestions = relations?.suggestions ?? [];

  return (
    <section className="dossier-section ai-block" aria-labelledby={`ai-on-${nodeId}`}>
      <div className="section-head">
        <h3 className="section-title" id={`ai-on-${nodeId}`}>
          <Sparkles size={15} aria-hidden="true" /> AI-анализ
        </h3>
        <Badge tone="muted">черновики</Badge>
      </div>
      <p className="hint">
        Модель <span className="mono">{ai.model}</span> ({ai.provider}). Ответы проверяются схемой:
        неизвестные URL удаляются, связи создаются только с существующими узлами и только как
        гипотезы (HYPOTHESIS) с цитатой из текста.
      </p>

      <div className="ai-actions">
        <button
          type="button"
          className="btn btn--sm"
          onClick={() => void analyze(false)}
          disabled={busy !== null}
        >
          {busy === 'analyze' ? (
            <LoaderCircle size={14} className="spin" aria-hidden="true" />
          ) : (
            <Sparkles size={14} aria-hidden="true" />
          )}
          Разбор текста
        </button>
        <button
          type="button"
          className="btn btn--sm"
          onClick={() => void analyze(true)}
          disabled={busy !== null || !canEdit}
          title={canEdit ? 'Разобрать и сохранить черновик в заметки к объекту' : readOnlyReason}
        >
          {busy === 'analyzeSave' ? (
            <LoaderCircle size={14} className="spin" aria-hidden="true" />
          ) : null}
          Разбор → в заметку
        </button>
        <button
          type="button"
          className="btn btn--sm"
          onClick={() => void suggestRelations()}
          disabled={busy !== null}
        >
          {busy === 'relations' ? (
            <LoaderCircle size={14} className="spin" aria-hidden="true" />
          ) : null}
          Гипотезы связей
        </button>
      </div>

      {!canEdit && readOnlyReason && <p className="fine-print">{readOnlyReason}</p>}

      {error && (
        <p className="form-error" role="alert">
          <TriangleAlert size={14} aria-hidden="true" /> {error}
        </p>
      )}

      {analysis && (
        <div className="ai-result" aria-live="polite">
          <p className="ai-result__eyebrow">Черновик разбора</p>
          <p className="ai-result__summary">{analysis.summary}</p>
          {analysis.key_points.length > 0 && (
            <ul className="ai-result__list">
              {analysis.key_points.map((point, index) => (
                <li key={index}>{point}</li>
              ))}
            </ul>
          )}
          {analysis.topics.length > 0 && (
            <div className="tag-row" aria-label="Темы, предложенные AI">
              {analysis.topics.map((topic, index) => (
                <span key={index} className="tag">
                  {topic}
                </span>
              ))}
            </div>
          )}
          {analysis.hypotheses.length > 0 && (
            <>
              <p className="ai-result__eyebrow ai-result__eyebrow--hypothesis">
                Гипотезы для проверки
              </p>
              <ul className="ai-result__list ai-result__list--hypothesis">
                {analysis.hypotheses.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </>
          )}
          {analysis.saved_note_id && (
            <p className="ai-result__saved">Сохранено в заметки к объекту.</p>
          )}
          <p className="fine-print">{analysis.disclaimer}</p>
        </div>
      )}

      {relations && (
        <div className="ai-result" aria-live="polite">
          <p className="ai-result__eyebrow">Предложения связей</p>
          {relations.notice && <p className="hint">{relations.notice}</p>}
          {pendingSuggestions.length > 0 && (
            <ul className="ai-suggestions">
              {pendingSuggestions.map((item, index) => (
                <li key={`${item.candidate_id}-${item.proposed_edge_type}-${index}`} className="ai-suggestion">
                  <div className="ai-suggestion__head">
                    <span className="ai-suggestion__type">
                      <EdgeStroke style="hypothesis" width={34} />
                      {edgeTypeLabel(item.proposed_edge_type)}
                    </span>
                    <Badge tone="hypothesis">{statusLabel(item.verification_status)}</Badge>
                  </div>
                  <button
                    type="button"
                    className="link-btn ai-suggestion__candidate"
                    onClick={() => selectNode(item.candidate_id)}
                    title="Открыть объект-кандидат"
                  >
                    {item.candidate_title}
                  </button>
                  <blockquote className="ai-suggestion__quote">«{item.evidence_quote}»</blockquote>
                  <p className="ai-suggestion__rationale">{item.rationale}</p>
                  <p className="ai-suggestion__meta">
                    уверенность {Math.round(item.confidence * 100)}% ·{' '}
                    {item.evidence_url}
                    {item.edge_created === true
                      ? ' · связь создана как гипотеза'
                      : item.edge_id
                        ? ' · связь уже была'
                        : ''}
                  </p>
                </li>
              ))}
            </ul>
          )}
          {relations.rejected_count > 0 && (
            <p className="fine-print">
              Отклонено при проверке: {relations.rejected_count} (не прошли проверку цитаты, схемы или
              ссылки на несуществующий объект).
            </p>
          )}
          {pendingSuggestions.length > 0 && canEdit && (
            <button
              type="button"
              className="btn btn--sm btn--accent"
              onClick={() => void applyRelations()}
              disabled={busy !== null}
            >
              {busy === 'apply' ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : null}
              Применить как гипотезы
            </button>
          )}
          {pendingSuggestions.length > 0 && !canEdit && readOnlyReason && (
            <p className="fine-print">{readOnlyReason}</p>
          )}
          <p className="fine-print">{relations.disclaimer}</p>
        </div>
      )}
    </section>
  );
}
