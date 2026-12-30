import { useMemo } from 'react';
import { GitCompareArrows, Search, X } from 'lucide-react';
import type { MapViewMode } from '../api/types';
import { useAtlas } from '../state/AtlasContext';
import { matchHighlightNodes } from '../lib/graphViews';
import { COMPARE_STATUS_LABELS, compareColor } from '../lib/labels';

export const MAP_VIEWS: {
  id: MapViewMode;
  label: string;
  title: string;
  description: string;
  badge: string;
}[] = [
  {
    id: 'normal',
    label: 'Лист',
    title: 'Обычный атласный лист: все объекты и связи',
    description: '',
    badge: '',
  },
  {
    id: 'aggregate',
    label: 'Домены',
    title: 'Агрегировать страницы, сайты и домены по домену',
    description:
      'Страницы, сайты и домены одного адреса свёрнуты в узел-группу. Смысловые связи и темы остаются на листе.',
    badge: 'агрегация по доменам',
  },
  {
    id: 'communities',
    label: 'Сообщества',
    title: 'Сгруппировать связные сообщества алгоритмом Лувена (Louvain)',
    description:
      'Соседние по связям объекты объединены в сообщества по модульности графа. Изолированные объекты не сворачиваются. Это представление листа, а не данные базы.',
    badge: 'сообщества Louvain',
  },
  {
    id: 'leaves',
    label: 'Листья',
    title: 'Свернуть листовые страницы к их соседу',
    description:
      'Страницы с единственной связью свернуты в группы возле своего соседа, чтобы очистить лист от периферии.',
    badge: 'листья свёрнуты',
  },
  {
    id: 'degree',
    label: 'Степень',
    title: 'Тепловая карта степени узлов: от низкой к высокой',
    description:
      'Цвет узла показывает число связей на листе: от низкой степени через среднюю к высокой.',
    badge: 'степень узлов',
  },
];

export function mapViewMeta(view: MapViewMode) {
  return MAP_VIEWS.find((item) => item.id === view) ?? MAP_VIEWS[0];
}

/** Map view switcher, highlight search and comparison overlay controls. */
export function MapViewBar() {
  const {
    mapGraph,
    mapView,
    setMapView,
    mapHighlight,
    setMapHighlight,
    comparison,
    comparisonLoading,
    clearComparison,
    theme,
  } = useAtlas();

  const meta = mapViewMeta(mapView);
  const matches = useMemo(() => matchHighlightNodes(mapGraph, mapHighlight), [mapGraph, mapHighlight]);
  const query = mapHighlight.trim();

  return (
    <div className="mapview">
      <div className="mapview__row">
        <div className="mapview__modes" role="group" aria-label="Вид карты">
          {MAP_VIEWS.map((item) => {
            const active = mapView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={`mapview__mode ${active ? 'is-active' : ''}`}
                aria-pressed={active}
                onClick={() => setMapView(item.id)}
                title={item.title}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <div className="mapview__search">
          <label className="sr-only" htmlFor="map-highlight-input">
            Подсветить объекты на карте
          </label>
          <Search size={14} aria-hidden="true" className="mapview__search-icon" />
          <input
            id="map-highlight-input"
            type="search"
            className="input input--sm mapview__search-input"
            placeholder="Подсветить на карте…"
            value={mapHighlight}
            onChange={(event) => setMapHighlight(event.target.value)}
            maxLength={120}
            autoComplete="off"
            aria-describedby="map-highlight-status"
          />
          {mapHighlight && (
            <button
              type="button"
              className="iconbtn iconbtn--xs mapview__search-clear"
              onClick={() => setMapHighlight('')}
              aria-label="Снять подсветку"
              title="Снять подсветку"
            >
              <X size={12} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      <p className="mapview__status" id="map-highlight-status" role="status">
        {query
          ? matches.size > 0
            ? `Подсвечено объектов: ${matches.size}`
            : 'Совпадений на листе нет — уточните запрос.'
          : meta.description}
      </p>

      {mapView === 'degree' && (
        <div className="mapview__legend" aria-label="Шкала степени узлов">
          <span className="fine-print">Степень:</span>
          <span className="mapview__scale" aria-hidden="true" />
          <span className="fine-print">низкая → средняя → высокая</span>
        </div>
      )}

      {(comparison || comparisonLoading) && (
        <div className="mapview__compare" role="status">
          <span className="mapview__compare-head">
            <GitCompareArrows size={14} aria-hidden="true" />
            {comparisonLoading
              ? 'Сравниваем обходы…'
              : `Наложение сравнения: ${comparison?.base_job.id.slice(0, 8)} → ${comparison?.head_job.id.slice(0, 8)}`}
          </span>
          {comparison && (
            <span className="mapview__compare-legend">
              {(['added', 'changed', 'removed', 'not_checked'] as const).map((status) => (
                <span key={status} className="mapview__compare-item">
                  <span
                    className="mapview__swatch"
                    style={{ background: compareColor(status, theme) ?? undefined }}
                    aria-hidden="true"
                  />
                  {COMPARE_STATUS_LABELS[status]}
                </span>
              ))}
            </span>
          )}
          <button
            type="button"
            className="btn btn--sm btn--ghost"
            onClick={clearComparison}
            title="Снять наложение сравнения с карты"
          >
            <X size={13} aria-hidden="true" /> Снять наложение
          </button>
        </div>
      )}
    </div>
  );
}
