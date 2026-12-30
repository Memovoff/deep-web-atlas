import { Compass, LoaderCircle, RotateCcw, TriangleAlert } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { countLabel, formatDateTime, relativeTime } from '../lib/format';
import { Badge } from './ui';
import { BrandMark } from './BrandMark';
import { GraphCanvas } from './GraphCanvas';
import { MapViewBar, mapViewMeta } from './MapViewBar';

/**
 * The central map plate: a Sigma canvas with a cartouche, neatline corners and
 * honest loading / empty / error states (no mock data is ever drawn here).
 */
export function MapPlate() {
  const atlas = useAtlas();
  const {
    graph,
    mapGraph,
    graphLoading,
    graphError,
    mode,
    workspace,
    workspaces,
    workspacesLoading,
    filters,
    activeFilterCount,
    resetFilters,
    setGraphQuery,
    openLeftTab,
    refreshGraph,
    openGlobal,
    mapView,
  } = atlas;

  const meta = mapGraph?.meta ?? graph?.meta ?? null;
  const viewMeta = mapViewMeta(mapView);
  const sheetTitle =
    mode === 'global'
      ? 'Глобальный атлас'
      : workspace?.title ?? (workspacesLoading ? 'Загрузка исследования…' : 'Исследование');
  const eyebrow =
    mode === 'global' ? 'Лист I · Глобальный обзор' : 'Лист I · Локальное исследование';

  const hasGraph = Boolean(graph);
  const isEmpty = hasGraph && graph!.nodes.length === 0;
  const filtered = activeFilterCount > 0;
  const isDemo = Boolean(meta?.is_demo || (mode === 'local' && workspace?.is_demo));
  const canCrawl = mode === 'local' && Boolean(workspace) && !workspace!.is_demo;
  const linkedWorkspaceMissing =
    mode === 'local' && !workspacesLoading && !workspace && !graphError && workspaces.length > 0;
  const showMissing =
    linkedWorkspaceMissing ||
    (mode === 'local' && Boolean(graphError) && graphError!.toLowerCase().includes('не найдено'));

  return (
    <section className="plate" aria-label="Карта связей">
      <div className="plate__frame" aria-hidden="true">
        <span className="plate__corner plate__corner--tl" />
        <span className="plate__corner plate__corner--tr" />
        <span className="plate__corner plate__corner--bl" />
        <span className="plate__corner plate__corner--br" />
      </div>

      <header className="plate__cartouche">
        <p className="eyebrow">{eyebrow}</p>
        <h1 className="plate__title">{sheetTitle}</h1>
        {meta && hasGraph && (
          <p className="plate__meta">
            <span>
              {countLabel(meta.shown_nodes, ['объект', 'объекта', 'объектов'])} ·{' '}
              {countLabel(meta.shown_edges, ['связь', 'связи', 'связей'])}
            </span>
            {isDemo && <Badge tone="demo">демо-набор</Badge>}
            {mapView !== 'normal' ? (
              <Badge tone="muted">{viewMeta.badge}</Badge>
            ) : (
              meta.grouped_by_domain && <Badge tone="muted">группы по доменам</Badge>
            )}
            {meta.last_crawl_finished_at && (
              <span className="plate__fresh" title={formatDateTime(meta.last_crawl_finished_at)}>
                обход завершён {relativeTime(meta.last_crawl_finished_at)}
              </span>
            )}
          </p>
        )}
        {hasGraph && meta && meta.truncated_nodes && (
          <p className="plate__limit-note" role="status">
            Показаны не все объекты: {meta.shown_nodes} из {meta.matched_nodes}. Сузьте фильтр или
            запустите обход с меньшим лимитом.
          </p>
        )}
        {hasGraph && !isEmpty && <MapViewBar />}
      </header>

      {filtered && (
        <div className="plate__filters" role="status">
          {filters.q.trim() && (
            <span className="plate-chip">
              <span>Фильтр листа: «{filters.q.trim()}»</span>
              <button
                type="button"
                onClick={() => setGraphQuery('')}
                aria-label="Снять текстовый фильтр"
              >
                ×
              </button>
            </span>
          )}
          <button type="button" className="btn btn--ghost btn--sm" onClick={resetFilters}>
            <RotateCcw size={13} aria-hidden="true" />
            Сбросить фильтры{activeFilterCount > 0 ? ` (${activeFilterCount})` : ''}
          </button>
        </div>
      )}

      <GraphCanvas />

      {graphLoading && !hasGraph && !graphError && (
        <div className="plate__veil" role="status" aria-live="polite">
          <LoaderCircle className="spin" size={22} aria-hidden="true" />
          <p>Загружаем лист…</p>
        </div>
      )}

      {showMissing && (
        <PlateState
          watermark
          icon={<Compass size={22} aria-hidden="true" />}
          title="Исследование не найдено"
          text="Возможно, оно было удалено или ссылка содержит опечатку. Выберите другое исследование в журнале или вернитесь к глобальному атласу."
          actions={
            <>
              <button type="button" className="btn btn--primary" onClick={openGlobal}>
                К глобальному атласу
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => openLeftTab('research')}
              >
                Открыть журнал
              </button>
            </>
          }
        />
      )}

      {graphError && !showMissing && (
        <PlateState
          icon={<TriangleAlert size={22} aria-hidden="true" />}
          title="Не удалось загрузить лист"
          text={graphError}
          actions={
            <>
              <button type="button" className="btn btn--primary" onClick={refreshGraph}>
                <RotateCcw size={14} aria-hidden="true" />
                Повторить
              </button>
              {mode === 'local' && (
                <button type="button" className="btn" onClick={openGlobal}>
                  К глобальному атласу
                </button>
              )}
            </>
          }
        />
      )}

      {isEmpty && !graphLoading && !graphError && !showMissing && (
        <PlateState
          watermark
          icon={<BrandMark size={44} />}
          title={filtered ? 'Под фильтр ничего не попало' : mode === 'global' ? 'В глобальном атласе пока пусто' : 'Лист пуст'}
          text={
            filtered
              ? 'Снимите часть фильтров или измените запрос — на листе появятся сохранённые объекты.'
              : mode === 'global'
                ? 'Глобальный атлас собирает все ваши исследования, кроме демо-набора. Создайте исследование и запустите обход публичного сайта — его карта появится здесь.'
                : isDemo
                  ? 'Демо-набор пуст: создайте собственное исследование, чтобы обходить сайты и строить карту.'
                  : 'Здесь появятся страницы, ссылки и смысловые связи после первого обхода. Укажите стартовый URL в журнале слева — обход идёт по правилам robots.txt и не выходит за заданные лимиты.'
          }
          actions={
            filtered ? (
              <button type="button" className="btn btn--primary" onClick={resetFilters}>
                <RotateCcw size={14} aria-hidden="true" />
                Сбросить фильтры
              </button>
            ) : mode === 'global' ? (
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => openLeftTab('research')}
              >
                Создать исследование
              </button>
            ) : canCrawl ? (
              <>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => openLeftTab('research')}
                >
                  Запустить обход
                </button>
                <button type="button" className="btn" onClick={() => openLeftTab('layers')}>
                  Добавить объект вручную
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => openLeftTab('research')}
              >
                Создать своё исследование
              </button>
            )
          }
        />
      )}

      {hasGraph && !isEmpty && (
        <span className="sr-only" aria-live="polite">
          {selectionSummary(atlas.selection, mapGraph?.nodes ?? graph?.nodes ?? [])}
        </span>
      )}
    </section>
  );
}

function selectionSummary(
  selection: ReturnType<typeof useAtlas>['selection'],
  nodes: NonNullable<ReturnType<typeof useAtlas>['graph']>['nodes'],
): string {
  if (!selection) return '';
  if (selection.kind === 'node' || selection.kind === 'cluster') {
    const node = nodes.find((item) => item.id === selection.id);
    return node ? `Выбран объект: ${node.title}` : 'Выбран объект на карте';
  }
  return 'Выбрана связь на карте';
}

interface PlateStateProps {
  icon: React.ReactNode;
  title: string;
  text: string;
  actions?: React.ReactNode;
  watermark?: boolean;
}

function PlateState({ icon, title, text, actions, watermark }: PlateStateProps) {
  return (
    <div className={`plate__state ${watermark ? 'plate__state--watermark' : ''}`}>
      <div className="plate__state-card">
        <div className="plate__state-icon" aria-hidden="true">
          {icon}
        </div>
        <h2 className="plate__state-title">{title}</h2>
        <p className="plate__state-text">{text}</p>
        {actions && <div className="plate__state-actions">{actions}</div>}
      </div>
    </div>
  );
}
