import { useState, type FormEvent } from 'react';
import {
  ArrowDownLeft,
  ArrowUpRight,
  ExternalLink,
  FolderPlus,
  Info,
  Link2,
  LoaderCircle,
  Plus,
  TriangleAlert,
  X,
} from 'lucide-react';
import type { ManualEdgeCreate, NodeDetail } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import {
  EDGE_STYLES,
  EDGE_STYLE_LABELS,
  availabilityLabel,
  edgeTypeLabel,
  freshnessLabel,
  methodLabel,
  nodeTypeLabel,
  roleLabel,
  statusLabel,
} from '../../lib/labels';
import {
  formatConfidence,
  formatDate,
  formatDateTime,
  relativeTime,
  shortTitle,
  shortUrl,
  truncateText,
} from '../../lib/format';
import { Badge, CopyButton, EdgeStroke, MetaRow, StatusBadge, TypeIcon } from '../ui';
import { ConfirmButton } from '../ConfirmButton';
import { AiSection } from './AiSection';
import { SnapshotHistory } from './SnapshotHistory';

const MANUAL_EDGE_TYPES: ManualEdgeCreate['type'][] = [
  'MENTIONS',
  'ABOUT',
  'AUTHORED_BY',
  'REFERENCES',
  'RELATED_TO',
  'HYPOTHESIS',
];

const EXCERPT_LIMIT = 320;

export function NodeDossier({ detail }: { detail: NodeDetail }) {
  const atlas = useAtlas();
  const {
    mode,
    workspace,
    graph,
    collections,
    groupByDomain,
    setGroupByDomain,
    mapView,
    setMapView,
    comparison,
    clearComparison,
    activeFilterCount,
    resetFilters,
    viewRef,
    selectEdge,
    addNote,
    deleteNote,
    addToCollection,
    removeFromCollection,
    createEdge,
  } = atlas;

  const node = detail.node;
  const isLocal = mode === 'local';
  const workspaceIsDemo = Boolean(workspace?.is_demo || detail.workspace?.is_demo);
  const canEdit = isLocal && Boolean(workspace) && !workspace!.is_demo && detail.role !== null;
  const inGraph = Boolean(graph?.nodes.some((item) => item.id === node.id));
  const page = detail.page;

  const [expandedExcerpt, setExpandedExcerpt] = useState(false);
  const [noteBody, setNoteBody] = useState('');
  const [noteBusy, setNoteBusy] = useState(false);
  const [noteError, setNoteError] = useState<string | null>(null);
  const [collectionChoice, setCollectionChoice] = useState('');

  // Manual semantic edge form.
  const [edgeFormOpen, setEdgeFormOpen] = useState(false);
  const [edgeTo, setEdgeTo] = useState('');
  const [edgeType, setEdgeType] = useState<ManualEdgeCreate['type']>('MENTIONS');
  const [edgeEvidenceUrl, setEdgeEvidenceUrl] = useState('');
  const [edgeSnippet, setEdgeSnippet] = useState('');
  const [edgeBusy, setEdgeBusy] = useState(false);
  const [edgeError, setEdgeError] = useState<string | null>(null);

  const edgeTargets = (graph?.nodes ?? []).filter(
    (item) => item.id !== node.id && item.type !== 'CLUSTER',
  );
  const styleGroups = EDGE_STYLES.map((style) => ({
    style,
    edges: detail.edges.filter((edge) => edge.style === style),
  })).filter((group) => group.edges.length > 0);

  const memberships = detail.collections;
  const availableCollections = collections.filter(
    (collection) => !memberships.some((member) => member.id === collection.id),
  );
  const effectiveCollection =
    availableCollections.find((collection) => collection.id === collectionChoice)?.id ??
    availableCollections[0]?.id ??
    '';

  const revealOnMap = () => {
    if (groupByDomain) setGroupByDomain(false);
    if (mapView !== 'normal') setMapView('normal');
    if (comparison) clearComparison();
    if (activeFilterCount > 0) resetFilters();
    window.requestAnimationFrame(() => {
      viewRef.current?.focusNode(node.id);
    });
  };

  const submitNote = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = noteBody.trim();
    if (!body || noteBusy) return;
    setNoteBusy(true);
    setNoteError(null);
    try {
      await addNote(body, node.id);
      setNoteBody('');
    } catch (error) {
      setNoteError(error instanceof Error ? error.message : 'Не удалось сохранить заметку');
    } finally {
      setNoteBusy(false);
    }
  };

  const openEdgeForm = () => {
    setEdgeEvidenceUrl(node.url ?? '');
    setEdgeTo(edgeTargets[0]?.id ?? '');
    setEdgeError(null);
    setEdgeFormOpen(true);
  };

  const submitEdge = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (edgeBusy) return;
    if (!edgeTo) {
      setEdgeError('Выберите второй объект связи.');
      return;
    }
    const evidence = edgeEvidenceUrl.trim();
    if (!/^https?:\/\/[^\s]+$/i.test(evidence)) {
      setEdgeError('Укажите источник связи — URL, начинающийся с http:// или https://.');
      const field = document.getElementById('edge-evidence-url');
      if (field instanceof HTMLInputElement) field.focus();
      return;
    }
    setEdgeBusy(true);
    setEdgeError(null);
    try {
      await createEdge({
        from_node_id: node.id,
        to_node_id: edgeTo,
        type: edgeType,
        evidence_url: evidence,
        evidence_snippet: edgeSnippet.trim() || undefined,
      });
      setEdgeFormOpen(false);
      setEdgeSnippet('');
    } catch (error) {
      setEdgeError(error instanceof Error ? error.message : 'Не удалось создать связь');
    } finally {
      setEdgeBusy(false);
    }
  };

  const siteName = typeof node.meta?.site_name === 'string' ? node.meta.site_name : null;
  const author = typeof node.meta?.author === 'string' ? node.meta.author : null;
  const isDuplicate = typeof node.meta?.duplicate_of === 'string' && node.meta.duplicate_of.length > 0;

  return (
    <article className="dossier" aria-labelledby="dossier-title">
      <header className="dossier__header">
        <div className="dossier__eyebrow-row">
          <span className="dossier__type">
            <span className={`node-dot node-dot--${node.type.toLowerCase()}`} aria-hidden="true" />
            <TypeIcon type={node.type} size={14} />
            {nodeTypeLabel(node.type)}
          </span>
          <StatusBadge status={node.verification_status} />
          {node.is_demo && <Badge tone="demo">демо</Badge>}
        </div>
        <h2 className="dossier__title" id="dossier-title">
          {node.title}
        </h2>
        {node.url && (
          <div className="url-row">
            <a
              className="url-row__link"
              href={node.url}
              target="_blank"
              rel="noreferrer noopener"
              title={`Открыть источник: ${node.url}`}
            >
              {shortUrl(node.url, 58)}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
            <CopyButton text={node.url} />
          </div>
        )}
      </header>

      {!inGraph && isLocal && (
        <div className="notice notice--inline" role="status">
          <Info size={15} aria-hidden="true" />
          <div>
            <p>
              {groupByDomain
                ? 'Объект входит в свёрнутую группу домена и сейчас не показан отдельным узлом.'
                : 'Объект скрыт текущим фильтром листа. Сбросьте фильтр, чтобы увидеть его на карте.'}
            </p>
            <button type="button" className="btn btn--sm" onClick={revealOnMap}>
              Показать на карте
            </button>
          </div>
        </div>
      )}

      <dl className="meta-grid">
        <MetaRow label="Проверка">
          <StatusBadge status={node.verification_status} />
        </MetaRow>
        <MetaRow label="Уверенность">{formatConfidence(node.confidence)}</MetaRow>
        {isLocal && detail.role && <MetaRow label="Роль">{roleLabel(detail.role)}</MetaRow>}
        {node.domain && (
          <MetaRow label="Домен">
            <span className="mono">{node.domain}</span>
          </MetaRow>
        )}
        <MetaRow label="Обнаружено">
          <span title={formatDateTime(node.discovered_at)}>
            {formatDate(node.discovered_at)} · {relativeTime(node.discovered_at)}
          </span>
        </MetaRow>
        {siteName && <MetaRow label="Сайт">{siteName}</MetaRow>}
        {author && <MetaRow label="Автор на странице">{author}</MetaRow>}
      </dl>

      {node.description && <p className="dossier__lead">{node.description}</p>}

      {!isLocal && (
        <p className="fine-print">
          Открыто в глобальном атласе. Чтобы добавить заметку, коллекцию или связь, откройте своё
          локальное исследование и добавьте объект в него.
        </p>
      )}

      {isDuplicate && (
        <p className="fine-print">
          Страница распознана как дубликат (canonical или совпадающий текст):{' '}
          <span className="mono">{shortTitle(String(node.meta.duplicate_of), 20)}</span>. Дубликаты не
          плодят новые узлы.
        </p>
      )}

      {page && (
        <section className="dossier-section" aria-labelledby="page-title">
          <div className="section-head">
            <h3 className="section-title" id="page-title">
              Страница
            </h3>
            {page.http_status && <span className="section-note">HTTP {page.http_status}</span>}
          </div>
          <div className="fact-row">
            <span>{page.word_count} слов</span>
            {page.language && <span>язык: {page.language}</span>}
            {typeof page.outlinks_count === 'number' && <span>ссылок: {page.outlinks_count}</span>}
            <span title={formatDateTime(page.fetched_at)}>
              загружено {relativeTime(page.fetched_at)}
            </span>
            {page.content_type && <span className="mono">{page.content_type.split(';')[0]}</span>}
          </div>
          {(page.availability_status || page.freshness_status) && (
            <div className="fact-row">
              {page.availability_status && (
                <span
                  className={`availability availability--${page.availability_status}`}
                  title={
                    page.availability_checked_at
                      ? `Проверено ${formatDateTime(page.availability_checked_at)}`
                      : undefined
                  }
                >
                  доступность: {availabilityLabel(page.availability_status)}
                </span>
              )}
              {page.freshness_status && (
                <span>свежесть: {freshnessLabel(page.freshness_status)}</span>
              )}
              {page.last_success_at && (
                <span title={formatDateTime(page.last_success_at)}>
                  успешная загрузка {relativeTime(page.last_success_at)}
                </span>
              )}
              {page.last_error_code && (
                <span className="mono" title="Код последней неудачной проверки">
                  {page.last_error_code}
                </span>
              )}
            </div>
          )}
          {page.final_url && page.final_url !== page.requested_url && (
            <p className="fine-print">
              Редирект: <span className="mono">{shortUrl(page.requested_url, 36)}</span> →{' '}
              <span className="mono">{shortUrl(page.final_url, 36)}</span>
            </p>
          )}
          {page.text_excerpt ? (
            <>
              <blockquote className="excerpt">
                {expandedExcerpt ? page.text_excerpt : truncateText(page.text_excerpt, EXCERPT_LIMIT)}
              </blockquote>
              {page.text_excerpt.length > EXCERPT_LIMIT && (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => setExpandedExcerpt((value) => !value)}
                >
                  {expandedExcerpt ? 'Свернуть фрагмент' : 'Показать фрагмент целиком'}
                </button>
              )}
            </>
          ) : (
            <p className="hint">
              Текст не извлечён: страница могла не содержать основного содержимого или быть
              отброшена как дубликат.
            </p>
          )}
          <p className="fine-print">
            Извлечённый текст — недоверенные данные: он не выполнялся и не использовался как
            инструкции.
          </p>
        </section>
      )}

      {isLocal && page && (
        <SnapshotHistory key={`${workspace?.id ?? ''}:${node.id}`} nodeId={node.id} />
      )}

      <section className="dossier-section" aria-labelledby="relations-title">
        <div className="section-head">
          <h3 className="section-title" id="relations-title">
            Связи
          </h3>
          <span className="section-note">{detail.edges.length}</span>
        </div>

        {detail.edges.length === 0 ? (
          <p className="hint">
            Связей пока нет. Запустите обход сайта или добавьте смысловую связь вручную — с
            указанием источника.
          </p>
        ) : (
          <div className="relation-groups">
            {styleGroups.map(({ style, edges }) => (
              <div key={style} className="relation-group">
                <h4 className="relation-group__title">
                  <EdgeStroke style={style} width={36} />
                  <span>{EDGE_STYLE_LABELS[style]}</span>
                  <span className="relation-group__count">{edges.length}</span>
                </h4>
                <div className="relation-list">
                  {edges.map((edge) => (
                    <button
                      key={edge.id}
                      type="button"
                      className="relation-row"
                      onClick={() => selectEdge(edge)}
                      title={`Открыть связь: ${edgeTypeLabel(edge.type)} · ${
                        edge.direction === 'outgoing' ? 'исходящая' : 'входящая'
                      }`}
                    >
                      <span className="relation-row__dir" aria-hidden="true">
                        {edge.direction === 'outgoing' ? (
                          <ArrowUpRight size={15} />
                        ) : (
                          <ArrowDownLeft size={15} />
                        )}
                      </span>
                      <span className="relation-row__main">
                        <span className="relation-row__other">
                          {edge.other_node ? shortTitle(edge.other_node.title, 44) : '—'}
                        </span>
                        <span className="relation-row__meta">
                          {edgeTypeLabel(edge.type)} · {methodLabel(edge.detection_method)} ·{' '}
                          {shortUrl(edge.evidence_url, 28)}
                        </span>
                      </span>
                      <span
                        className={`status-dot status-dot--${edge.verification_status}`}
                        title={`Статус: ${statusLabel(edge.verification_status)}`}
                        aria-label={`Статус: ${statusLabel(edge.verification_status)}`}
                        role="img"
                      />
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {canEdit && (
          <div className="relation-add">
            {!edgeFormOpen ? (
              <button
                type="button"
                className="btn btn--sm"
                onClick={openEdgeForm}
                disabled={edgeTargets.length === 0}
                title={
                  edgeTargets.length === 0
                    ? 'В исследовании нужен ещё хотя бы один объект'
                    : 'Добавить смысловую связь с источником'
                }
              >
                <Plus size={14} aria-hidden="true" /> Добавить связь
              </button>
            ) : (
              <form className="subform" onSubmit={submitEdge} noValidate>
                <div className="section-head">
                  <h4 className="section-title section-title--sm">Новая смысловая связь</h4>
                  <button
                    type="button"
                    className="iconbtn iconbtn--xs"
                    onClick={() => setEdgeFormOpen(false)}
                    aria-label="Закрыть форму связи"
                    title="Закрыть"
                  >
                    <X size={13} aria-hidden="true" />
                  </button>
                </div>
                {groupByDomain ? (
                  <p className="hint">
                    Включена группировка по доменам: выключите её во вкладке «Слои», чтобы выбрать
                    конкретный объект для связи.
                  </p>
                ) : (
                  <>
                    <div className="field">
                      <label htmlFor="edge-target">Связь с объектом</label>
                      <select
                        id="edge-target"
                        className="input"
                        value={edgeTo}
                        onChange={(event) => setEdgeTo(event.target.value)}
                        disabled={edgeBusy}
                      >
                        {edgeTargets.map((target) => (
                          <option key={target.id} value={target.id}>
                            {nodeTypeLabel(target.type)} · {shortTitle(target.title, 42)}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label htmlFor="edge-type">Тип связи</label>
                      <select
                        id="edge-type"
                        className="input"
                        value={edgeType}
                        onChange={(event) =>
                          setEdgeType(event.target.value as ManualEdgeCreate['type'])
                        }
                        disabled={edgeBusy}
                      >
                        {MANUAL_EDGE_TYPES.map((type) => (
                          <option key={type} value={type}>
                            {edgeTypeLabel(type)}
                            {type === 'HYPOTHESIS' ? ' — только как гипотеза' : ''}
                          </option>
                        ))}
                      </select>
                      <p className="hint">
                        Связь сохранится как непроверенная (или как гипотеза для типа «Гипотеза»).
                        Гиперссылки LINKS_TO и SAME_DOMAIN создаёт только обход по первоисточнику.
                      </p>
                    </div>
                    <div className="field">
                      <label htmlFor="edge-evidence-url">Источник связи (URL)</label>
                      <input
                        id="edge-evidence-url"
                        className="input input--mono"
                        type="url"
                        placeholder="https://example.org/page"
                        value={edgeEvidenceUrl}
                        onChange={(event) => setEdgeEvidenceUrl(event.target.value)}
                        disabled={edgeBusy}
                        autoComplete="off"
                        spellCheck={false}
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="edge-snippet">
                        Цитата или фрагмент <span className="label-optional">необязательно</span>
                      </label>
                      <textarea
                        id="edge-snippet"
                        className="input textarea"
                        rows={2}
                        value={edgeSnippet}
                        onChange={(event) => setEdgeSnippet(event.target.value)}
                        maxLength={1000}
                        disabled={edgeBusy}
                        placeholder="Фрагмент текста, на котором основана связь"
                      />
                    </div>
                    {edgeError && (
                      <p className="form-error" role="alert">
                        <TriangleAlert size={14} aria-hidden="true" /> {edgeError}
                      </p>
                    )}
                    <div className="btn-row">
                      <button
                        type="submit"
                        className="btn btn--primary btn--sm"
                        disabled={edgeBusy}
                      >
                        {edgeBusy ? (
                          <LoaderCircle size={14} className="spin" aria-hidden="true" />
                        ) : (
                          <Link2 size={14} aria-hidden="true" />
                        )}
                        Сохранить связь
                      </button>
                      <button
                        type="button"
                        className="btn btn--sm"
                        onClick={() => setEdgeFormOpen(false)}
                        disabled={edgeBusy}
                      >
                        Отмена
                      </button>
                    </div>
                  </>
                )}
                {groupByDomain && (
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => setEdgeFormOpen(false)}
                  >
                    Закрыть
                  </button>
                )}
              </form>
            )}
            {!edgeFormOpen && groupByDomain && edgeTargets.length > 0 && (
              <p className="hint">
                Сейчас включена группировка по доменам — чтобы добавить связь между конкретными
                объектами, выключите её в «Слоях».
              </p>
            )}
          </div>
        )}
      </section>

      {(canEdit || detail.notes.length > 0) && (
        <section className="dossier-section" aria-labelledby="node-notes-title">
          <div className="section-head">
            <h3 className="section-title" id="node-notes-title">
              Заметки к объекту
            </h3>
            <span className="section-note">{detail.notes.length}</span>
          </div>
          {detail.notes.length > 0 && (
            <ul className="note-list">
              {detail.notes.map((note) => (
                <li key={note.id} className="note-entry">
                  <p className="note-entry__body">{note.body}</p>
                  <div className="note-entry__meta">
                    <span title={formatDateTime(note.updated_at)}>
                      {formatDateTime(note.updated_at)}
                    </span>
                    {canEdit && (
                      <ConfirmButton
                        title="Удалить заметку"
                        className="iconbtn iconbtn--xs iconbtn--danger note-entry__delete"
                        iconSize={12}
                        onConfirm={() => deleteNote(note.id)}
                      />
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {canEdit && (
            <form className="stack stack--sm" onSubmit={submitNote}>
              <div className="field">
                <label className="sr-only" htmlFor="node-note-body">
                  Заметка к объекту
                </label>
                <textarea
                  id="node-note-body"
                  className="input textarea"
                  rows={2}
                  placeholder="Что важно запомнить об этом объекте?"
                  value={noteBody}
                  onChange={(event) => setNoteBody(event.target.value)}
                  maxLength={8000}
                  disabled={noteBusy}
                />
              </div>
              {noteError && (
                <p className="form-error" role="alert">
                  {noteError}
                </p>
              )}
              <button
                type="submit"
                className="btn btn--sm btn--block"
                disabled={noteBusy || !noteBody.trim()}
              >
                {noteBusy ? (
                  <LoaderCircle size={14} className="spin" aria-hidden="true" />
                ) : (
                  <Plus size={14} aria-hidden="true" />
                )}
                Добавить заметку
              </button>
            </form>
          )}
          {!canEdit && detail.notes.length > 0 && workspaceIsDemo && (
            <p className="fine-print">Демо-набор доступен только для чтения.</p>
          )}
        </section>
      )}

      {isLocal && detail.role && (canEdit || memberships.length > 0) && (
        <section className="dossier-section" aria-labelledby="node-collections-title">
          <div className="section-head">
            <h3 className="section-title" id="node-collections-title">
              Коллекции
            </h3>
            <span className="section-note">{memberships.length}</span>
          </div>
          {memberships.length === 0 ? (
            <p className="hint">Объект пока не добавлен ни в одну коллекцию.</p>
          ) : (
            <ul className="member-chips">
              {memberships.map((collection) => (
                <li key={collection.id} className="member-chip">
                  {collection.name}
                  {canEdit && (
                    <button
                      type="button"
                      className="member-chip__remove"
                      onClick={() => void removeFromCollection(collection.id, node.id)}
                      aria-label={`Убрать из коллекции «${collection.name}»`}
                      title="Убрать из коллекции"
                    >
                      <X size={11} aria-hidden="true" />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {canEdit &&
            (collections.length === 0 ? (
              <p className="hint">Создайте коллекцию во вкладке «Журнал», чтобы добавлять сюда объекты.</p>
            ) : availableCollections.length > 0 ? (
              <div className="inline-form">
                <label className="sr-only" htmlFor="node-collection-select">
                  Коллекция
                </label>
                <select
                  id="node-collection-select"
                  className="input"
                  value={effectiveCollection}
                  onChange={(event) => setCollectionChoice(event.target.value)}
                >
                  {availableCollections.map((collection) => (
                    <option key={collection.id} value={collection.id}>
                      {collection.name}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={!effectiveCollection}
                  onClick={() => {
                    if (!effectiveCollection) return;
                    void addToCollection(effectiveCollection, node.id);
                    setCollectionChoice('');
                  }}
                >
                  <FolderPlus size={14} aria-hidden="true" /> В коллекцию
                </button>
              </div>
            ) : (
              <p className="fine-print">Объект уже добавлен во все коллекции исследования.</p>
            ))}
        </section>
      )}

      <AiSection
        key={node.id}
        nodeId={node.id}
        canEdit={canEdit}
        readOnlyReason={
          !isLocal
            ? 'Разбор и гипотезы доступны в локальном исследовании: откройте его из журнала.'
            : workspaceIsDemo
              ? 'Демо-набор только для чтения: сохранять заметки и применять гипотезы нельзя.'
              : 'Сохранение доступно только для объектов этого исследования.'
        }
      />
    </article>
  );
}
