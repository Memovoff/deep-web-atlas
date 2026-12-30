import { useState, type FormEvent } from 'react';
import { Check, LoaderCircle, Plus, RotateCcw, TriangleAlert } from 'lucide-react';
import type { ManualNodeCreate, NodeType } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import {
  EDGE_STYLES,
  EDGE_STYLE_HINTS,
  EDGE_STYLE_LABELS,
  FILTERABLE_NODE_TYPES,
  NODE_TYPE_LABELS,
  clusterKindLabel,
  nodeTypeLabel,
} from '../../lib/labels';
import { plural, shortTitle } from '../../lib/format';
import { EdgeStroke, TypeIcon } from '../ui';
import { mapViewMeta } from '../MapViewBar';

type ManualNodeType = Exclude<NodeType, 'CLUSTER'>;

const ADDABLE_TYPES: ManualNodeType[] = [
  'PAGE',
  'DOMAIN',
  'WEBSITE',
  'PROJECT',
  'ORGANIZATION',
  'COMMUNITY',
  'TOPIC',
  'PERSON',
];

/** Filters, grouping, the accessible object index and manual node creation. */
export function LayersTab() {
  const {
    graph,
    mapGraph,
    mapView,
    comparison,
    graphLoading,
    mode,
    workspace,
    filters,
    toggleNodeType,
    toggleEdgeStyle,
    setIncludeRejected,
    resetFilters,
    activeFilterCount,
    groupByDomain,
    setGroupByDomain,
    selection,
    selectNode,
    selectCluster,
    createNode,
  } = useAtlas();

  const canEdit = mode === 'local' && Boolean(workspace) && !workspace!.is_demo;
  const displayGraph = mapGraph ?? graph;
  const meta = displayGraph?.meta ?? graph?.meta;
  const rawMeta = graph?.meta;
  const nodes = displayGraph?.nodes ?? [];
  const selectedId = selection && selection.kind !== 'edge' ? selection.id : null;
  const transformed = mapView !== 'normal' || Boolean(comparison);
  const viewMeta = mapViewMeta(mapView);

  const orderedNodes = [...nodes].sort((a, b) => {
    const degree = (b.degree || 0) - (a.degree || 0);
    return degree !== 0 ? degree : a.title.localeCompare(b.title, 'ru');
  });
  const indexLimit = 120;
  const visibleNodes = orderedNodes.slice(0, indexLimit);

  // ---------------------------------------------------------- manual node form
  const [nodeType, setNodeType] = useState<ManualNodeType>('PAGE');
  const [title, setTitle] = useState('');
  const [url, setUrl] = useState('');
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const cleanTitle = title.trim();
    const cleanUrl = url.trim();
    if (!cleanTitle) {
      setError(
        nodeType === 'DOMAIN'
          ? 'Укажите домен, например example.org.'
          : 'Укажите название объекта.',
      );
      return;
    }
    if (nodeType === 'PAGE' && !cleanUrl) {
      setError('Для страницы необходим URL, начинающийся с http:// или https://.');
      return;
    }
    if (cleanUrl && !/^https?:\/\/[^\s]+$/i.test(cleanUrl)) {
      setError('URL должен начинаться с http:// или https:// и не содержать пробелов.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const payload: ManualNodeCreate = {
        type: nodeType,
        title: cleanTitle,
        ...(cleanUrl ? { url: cleanUrl } : {}),
        ...(description.trim() ? { description: description.trim() } : {}),
      };
      await createNode(payload);
      setTitle('');
      setUrl('');
      setDescription('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось добавить объект');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <section className="panel-section" aria-labelledby="sheet-summary-title">
        <div className="section-head">
          <h3 className="section-title" id="sheet-summary-title">
            Лист на карте
          </h3>
          {graphLoading && <LoaderCircle size={14} className="spin" aria-label="Обновляем лист" />}
        </div>
        {meta ? (
          <>
            <p className="sheet-summary">
              {transformed ? (
                <>
                  На листе{' '}
                  <b>
                    {meta.shown_nodes} {plural(meta.shown_nodes, ['объект', 'объекта', 'объектов'])}
                  </b>{' '}
                  и{' '}
                  <b>
                    {meta.shown_edges} {plural(meta.shown_edges, ['связь', 'связи', 'связей'])}
                  </b>
                  : представление «{comparison ? 'сравнение обходов' : viewMeta.label}». Исходных
                  объектов: {rawMeta?.matched_nodes ?? meta.matched_nodes}.
                </>
              ) : (
                <>
                  Показано{' '}
                  <b>
                    {meta.shown_nodes} из {meta.matched_nodes}
                  </b>{' '}
                  {plural(meta.matched_nodes, ['объекта', 'объектов', 'объектов'])} и{' '}
                  <b>
                    {meta.shown_edges} из {meta.matched_edges}
                  </b>{' '}
                  {plural(meta.matched_edges, ['связи', 'связей', 'связей'])}.
                </>
              )}
              {(rawMeta ?? meta).truncated_nodes || (rawMeta ?? meta).truncated_edges
                ? ' Часть данных не поместилась в лист — сузьте фильтр.'
                : ''}
            </p>
            {transformed && (
              <p className="hint">
                Список ниже повторяет то, что сейчас нарисовано на карте. Участники свёрнутых групп
                доступны в досье группы; режим карты переключается на самом листе.
              </p>
            )}
          </>
        ) : (
          <p className="hint">Карта ещё не загружена.</p>
        )}
      </section>

      <section className="panel-section" aria-labelledby="node-types-title">
        <div className="section-head">
          <h3 className="section-title" id="node-types-title">
            Типы объектов
          </h3>
          <span className="section-note">
            {filters.nodeTypes.length ? `выбрано ${filters.nodeTypes.length}` : 'все'}
          </span>
        </div>
        <p className="hint">Пусто — показываются все типы. Выберите типы, чтобы оставить только их.</p>
        <div className="chip-set" role="group" aria-label="Фильтр по типам объектов">
          {FILTERABLE_NODE_TYPES.map((type) => {
            const active = filters.nodeTypes.includes(type);
            return (
              <button
                key={type}
                type="button"
                className={`filter-chip ${active ? 'is-active' : ''}`}
                aria-pressed={active}
                onClick={() => toggleNodeType(type)}
                title={NODE_TYPE_LABELS[type]}
              >
                <span className={`node-dot node-dot--${type.toLowerCase()}`} aria-hidden="true" />
                <span>{NODE_TYPE_LABELS[type]}</span>
                {active && <Check size={12} aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      </section>

      <section className="panel-section" aria-labelledby="edge-styles-title">
        <div className="section-head">
          <h3 className="section-title" id="edge-styles-title">
            Типы связей
          </h3>
          <span className="section-note">
            {filters.edgeStyles.length ? `выбрано ${filters.edgeStyles.length}` : 'все'}
          </span>
        </div>
        <p className="hint">Пусто — показываются все связи. Форма штриха одинакова на карте и в легенде.</p>
        <div className="chip-set chip-set--column" role="group" aria-label="Фильтр по стилям связей">
          {EDGE_STYLES.map((style) => {
            const active = filters.edgeStyles.includes(style);
            return (
              <button
                key={style}
                type="button"
                className={`style-chip ${active ? 'is-active' : ''}`}
                aria-pressed={active}
                onClick={() => toggleEdgeStyle(style)}
                title={EDGE_STYLE_HINTS[style]}
              >
                <EdgeStroke style={style} width={46} />
                <span className="style-chip__label">{EDGE_STYLE_LABELS[style]}</span>
                {active && <Check size={13} aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      </section>

      <section className="panel-section" aria-labelledby="view-flags-title">
        <div className="section-head">
          <h3 className="section-title" id="view-flags-title">
            Вид листа
          </h3>
        </div>
        <div className="stack stack--sm">
          <label className="switch">
            <input
              type="checkbox"
              checked={groupByDomain}
              onChange={(event) => setGroupByDomain(event.target.checked)}
            />
            <span className="switch__track" aria-hidden="true">
              <span className="switch__thumb" />
            </span>
            <span className="switch__text">
              <b>Группировать по доменам</b>
              <small>
                Страницы, сайты и домены сворачиваются в один узел-группу. Смысловые узлы и связи
                между группами остаются.
              </small>
            </span>
          </label>
          <label className="switch">
            <input
              type="checkbox"
              checked={filters.includeRejected}
              onChange={(event) => setIncludeRejected(event.target.checked)}
            />
            <span className="switch__track" aria-hidden="true">
              <span className="switch__thumb" />
            </span>
            <span className="switch__text">
              <b>Показывать отклонённые связи</b>
              <small>По умолчанию отклонённые при проверке связи скрыты с листа.</small>
            </span>
          </label>
          <button
            type="button"
            className="btn btn--sm"
            onClick={resetFilters}
            disabled={activeFilterCount === 0}
          >
            <RotateCcw size={14} aria-hidden="true" /> Сбросить фильтры
          </button>
        </div>
      </section>

      <section className="panel-section" aria-labelledby="objects-title">
        <div className="section-head">
          <h3 className="section-title" id="objects-title">
            Объекты на листе
          </h3>
          <span className="section-note">{nodes.length}</span>
        </div>
        {!nodes.length ? (
          <p className="hint">На листе нет объектов. Измените фильтры или запустите обход.</p>
        ) : (
          <>
            <p className="hint">
              Тот же выбор, что и кликом по карте, — удобно для клавиатуры и точных попаданий.
            </p>
            <ul className="object-list">
              {visibleNodes.map((node) => {
                const isCluster = node.type === 'CLUSTER';
                return (
                  <li key={node.id}>
                    <button
                      type="button"
                      className={`object-row ${selectedId === node.id ? 'is-selected' : ''}`}
                      onClick={() =>
                        isCluster ? selectCluster(node.id) : selectNode(node.id)
                      }
                      aria-current={selectedId === node.id ? 'true' : undefined}
                      title={`${
                        isCluster
                          ? clusterKindLabel(node.meta?.kind)
                          : nodeTypeLabel(node.type)
                      } · ${node.title}`}
                    >
                      <span className={`object-row__icon node-dot--${node.type.toLowerCase()}`}>
                        <TypeIcon type={node.type} size={14} />
                      </span>
                      <span className="object-row__title">{shortTitle(node.title, 44)}</span>
                      <span className="object-row__degree" title="Связей на листе">
                        {node.degree ?? 0}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {orderedNodes.length > indexLimit && (
              <p className="hint">
                Показаны первые {indexLimit} из {orderedNodes.length}. Уточните запрос или фильтр, чтобы
                сократить список.
              </p>
            )}
          </>
        )}
      </section>

      {canEdit && (
        <section className="panel-section" aria-labelledby="manual-node-title">
          <div className="section-head">
            <h3 className="section-title" id="manual-node-title">
              Добавить объект вручную
            </h3>
          </div>
          <p className="hint">
            Смысловой узел для того, чего нет в HTML: тема, проект, организация, персона. Он появится
            на листе как непроверенный, с источником-URL, если вы его укажете.
          </p>
          <form className="stack stack--sm" onSubmit={submit} noValidate>
            <div className="field">
              <label htmlFor="manual-node-type">Тип</label>
              <select
                id="manual-node-type"
                className="input"
                value={nodeType}
                onChange={(event) => setNodeType(event.target.value as ManualNodeType)}
                disabled={busy}
              >
                {ADDABLE_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {NODE_TYPE_LABELS[type]}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="manual-node-title-input">
                {nodeType === 'DOMAIN' ? 'Домен' : 'Название'}
              </label>
              <input
                id="manual-node-title-input"
                className="input"
                type="text"
                placeholder={nodeType === 'DOMAIN' ? 'example.org' : 'Например: Открытые данные'}
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                maxLength={300}
                disabled={busy}
                autoComplete="off"
              />
            </div>
            <div className="field">
              <label htmlFor="manual-node-url">
                URL{' '}
                <span className="label-optional">
                  {nodeType === 'PAGE' ? 'обязательно' : 'необязательно'}
                </span>
              </label>
              <input
                id="manual-node-url"
                className="input input--mono"
                type="url"
                placeholder="https://example.org/page"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                maxLength={2048}
                disabled={busy}
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <div className="field">
              <label htmlFor="manual-node-desc">
                Описание <span className="label-optional">необязательно</span>
              </label>
              <textarea
                id="manual-node-desc"
                className="input textarea"
                rows={2}
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                maxLength={4000}
                disabled={busy}
              />
            </div>
            {error && (
              <p className="form-error" role="alert">
                <TriangleAlert size={14} aria-hidden="true" /> {error}
              </p>
            )}
            <button type="submit" className="btn btn--primary btn--block" disabled={busy}>
              {busy ? (
                <LoaderCircle size={15} className="spin" aria-hidden="true" />
              ) : (
                <Plus size={15} aria-hidden="true" />
              )}
              Добавить объект
            </button>
          </form>
        </section>
      )}
    </div>
  );
}
