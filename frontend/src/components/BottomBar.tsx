import { useCallback, useState } from 'react';
import { Info, Layers, Maximize2 } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { EDGE_STYLES, EDGE_STYLE_HINTS, EDGE_STYLE_LABELS, EDGE_STYLE_SHORT } from '../lib/labels';
import { formatDateTime, relativeTime } from '../lib/format';
import { EdgeStroke } from './ui';
import { SystemDialog } from './SystemDialog';

/**
 * Footnote of the atlas: live sheet status and freshness, the clickable edge
 * grammar (also acts as a style filter), and view controls.
 */
export function BottomBar() {
  const {
    mode,
    workspace,
    graph,
    graphLoading,
    workspaceId,
    filters,
    toggleEdgeStyle,
    groupByDomain,
    setGroupByDomain,
    viewRef,
  } = useAtlas();
  const [systemOpen, setSystemOpen] = useState(false);
  const closeSystem = useCallback(() => setSystemOpen(false), []);

  const meta = graph?.meta;
  const lastCrawl = meta?.last_crawl_finished_at ?? null;
  const scopeLabel =
    mode === 'global'
      ? 'Глобальный атлас'
      : workspace
        ? `Локально · ${workspace.title}`
        : workspaceId
          ? 'Локальное исследование'
          : 'Атлас';

  const statusLine = meta
    ? `Показано ${meta.shown_nodes} из ${meta.matched_nodes} объектов · ${meta.shown_edges} из ${meta.matched_edges} связей` +
      (lastCrawl ? ` · последний обход ${relativeTime(lastCrawl)}` : ' · обходов ещё не было')
    : graphLoading
      ? 'Загружаем лист…'
      : 'Нет данных о листе';

  return (
    <>
      <footer className="bottombar" aria-label="Состояние листа и управление видом">
        <div className="bottombar__status">
          <span
            className={`status-led ${graph && !graphLoading ? 'is-on' : ''}`}
            aria-hidden="true"
          />
          <div className="bottombar__status-text">
            <span className="bottombar__scope" title={scopeLabel}>
              {scopeLabel}
            </span>
            <span className="bottombar__line" title={lastCrawl ? formatDateTime(lastCrawl) : undefined}>
              {statusLine}
              {meta?.is_demo ? ' · демо-набор' : ''}
            </span>
          </div>
        </div>

        <div className="bottombar__legend" role="group" aria-label="Легенда связей и фильтр по стилям">
          {EDGE_STYLES.map((style) => {
            const active = filters.edgeStyles.includes(style);
            return (
              <button
                key={style}
                type="button"
                className={`legend-toggle ${active ? 'is-active' : ''}`}
                aria-pressed={active}
                onClick={() => toggleEdgeStyle(style)}
                title={`${EDGE_STYLE_LABELS[style]}: ${EDGE_STYLE_HINTS[style]} Клик — оставить на листе только выбранные стили.`}
              >
                <EdgeStroke style={style} width={32} />
                <span>{EDGE_STYLE_SHORT[style]}</span>
              </button>
            );
          })}
        </div>

        <div className="bottombar__view">
          <button
            type="button"
            className="btn btn--sm btn--ghost"
            onClick={() => viewRef.current?.fit()}
            title="Показать весь лист целиком"
          >
            <Maximize2 size={14} aria-hidden="true" />
            <span className="btn__label">Весь лист</span>
          </button>
          <button
            type="button"
            className={`btn btn--sm btn--ghost bottombar__toggle ${groupByDomain ? 'is-active' : ''}`}
            aria-pressed={groupByDomain}
            onClick={() => setGroupByDomain(!groupByDomain)}
            title="Свернуть страницы, сайты и домены в группы по домену"
          >
            <Layers size={14} aria-hidden="true" />
            <span className="btn__label">Группы доменов</span>
          </button>
          <button
            type="button"
            className="btn btn--sm btn--ghost bottombar__toggle bottombar__toggle--info"
            onClick={() => setSystemOpen(true)}
            title="О системе, лимитах и границах данных"
          >
            <Info size={14} aria-hidden="true" />
            <span className="btn__label">О системе</span>
          </button>
        </div>
      </footer>
      <SystemDialog open={systemOpen} onClose={closeSystem} />
    </>
  );
}
