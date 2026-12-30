import { Compass } from 'lucide-react';
import { useAtlas } from '../../state/AtlasContext';
import {
  EDGE_STYLES,
  EDGE_STYLE_HINTS,
  EDGE_STYLE_LABELS,
  FILTERABLE_NODE_TYPES,
  NODE_TYPE_LABELS,
} from '../../lib/labels';
import { countLabel, formatDateTime, relativeTime } from '../../lib/format';
import { EdgeStroke } from '../ui';

/** Right panel when nothing is selected: how to read the map + honest sheet summary. */
export function DossierEmpty() {
  const { graph, mode, workspace, system, groupByDomain } = useAtlas();
  const meta = graph?.meta;
  const isDemo = Boolean(meta?.is_demo || (mode === 'local' && workspace?.is_demo));
  const coverage = meta?.coverage_statement ?? system?.coverage_statement;

  return (
    <div className="dossier dossier--empty">
      <div className="dossier-empty__intro">
        <span className="dossier-empty__emblem" aria-hidden="true">
          <Compass size={26} />
        </span>
        <h2 className="dossier__title dossier__title--empty">Досье объекта</h2>
        <p>
          Выберите узел или связь на карте — здесь появятся источник, доказательства, метод
          обнаружения и статус проверки.
        </p>
      </div>

      {isDemo && (
        <p className="notice notice--demo">
          {mode === 'local'
            ? 'Открыт демо-набор: синтетические данные (.example) для знакомства с картой. Он доступен только для чтения и не входит в глобальный атлас.'
            : system?.demo_disclaimer ??
              'Демо-набор синтетический: домены .example, совпадения случайны.'}
        </p>
      )}

      <section className="dossier-section" aria-labelledby="how-to-read-title">
        <div className="section-head">
          <h3 className="section-title" id="how-to-read-title">
            Как читать связи
          </h3>
        </div>
        <ul className="legend-list">
          {EDGE_STYLES.map((style) => (
            <li key={style} className="legend-row">
              <EdgeStroke style={style} width={46} />
              <div className="legend-row__text">
                <b>{EDGE_STYLE_LABELS[style]}</b>
                <span>{EDGE_STYLE_HINTS[style]}</span>
              </div>
            </li>
          ))}
        </ul>
        <p className="hint">
          У каждой связи есть первоисточник, метод обнаружения, дата и уверенность. Откройте связь
          кликом по строке в досье узла или по ребру на карте.
        </p>
      </section>

      <section className="dossier-section" aria-labelledby="node-colors-title">
        <div className="section-head">
          <h3 className="section-title" id="node-colors-title">
            Типы объектов
          </h3>
        </div>
        <ul className="type-legend">
          {FILTERABLE_NODE_TYPES.map((type) => (
            <li key={type}>
              <span className={`node-dot node-dot--${type.toLowerCase()}`} aria-hidden="true" />
              {NODE_TYPE_LABELS[type]}
            </li>
          ))}
          <li>
            <span className="node-dot node-dot--cluster node-dot--square" aria-hidden="true" />
            {groupByDomain ? 'Группа домена (включена)' : 'Группа домена (при группировке)'}
          </li>
        </ul>
      </section>

      <section className="dossier-section" aria-labelledby="sheet-facts-title">
        <div className="section-head">
          <h3 className="section-title" id="sheet-facts-title">
            Текущий лист
          </h3>
        </div>
        {meta ? (
          <dl className="meta-grid">
            <div>
              <dt>Режим</dt>
              <dd>{mode === 'global' ? 'Глобальный атлас' : 'Локальное исследование'}</dd>
            </div>
            <div>
              <dt>Объекты</dt>
              <dd>
                {countLabel(meta.shown_nodes, ['объект', 'объекта', 'объектов'])}
                {meta.matched_nodes !== meta.shown_nodes ? ` из ${meta.matched_nodes}` : ''}
              </dd>
            </div>
            <div>
              <dt>Связи</dt>
              <dd>
                {countLabel(meta.shown_edges, ['связь', 'связи', 'связей'])}
                {meta.matched_edges !== meta.shown_edges ? ` из ${meta.matched_edges}` : ''}
              </dd>
            </div>
            <div>
              <dt>Последний обход</dt>
              <dd title={formatDateTime(meta.last_crawl_finished_at)}>
                {meta.last_crawl_finished_at
                  ? relativeTime(meta.last_crawl_finished_at)
                  : 'ещё не было'}
              </dd>
            </div>
          </dl>
        ) : (
          <p className="hint">Лист ещё не загружен.</p>
        )}
        {coverage && <p className="fine-print">{coverage}</p>}
      </section>
    </div>
  );
}
