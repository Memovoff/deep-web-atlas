import { Layers, UnfoldHorizontal } from 'lucide-react';
import type { GraphNode, NodeType } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { NODE_TYPE_LABELS, clusterKindLabel, nodeTypeLabel } from '../../lib/labels';
import { Badge, MetaRow, TypeIcon } from '../ui';

interface ClusterMember {
  id: string;
  title: string;
  type: NodeType;
  url?: string | null;
  is_demo?: boolean;
}

/** Dossier for a synthetic aggregate cluster (domain, Louvain community or collapsed leaves). */
export function ClusterDossier({ cluster }: { cluster: GraphNode }) {
  const {
    selectNode,
    setGroupByDomain,
    groupByDomain,
    mapView,
    setMapView,
  } = useAtlas();
  const meta = (cluster.meta ?? {}) as Record<string, unknown>;
  const kind = typeof meta.kind === 'string' ? meta.kind : 'domain_cluster';
  const label = clusterKindLabel(kind);
  const members = Array.isArray(meta.members) ? (meta.members as ClusterMember[]) : [];
  const typeCounts =
    meta.type_counts && typeof meta.type_counts === 'object'
      ? (meta.type_counts as Record<string, number>)
      : {};
  const membersTotal = typeof meta.members_total === 'number' ? meta.members_total : members.length;
  const internalEdges = typeof meta.internal_edges === 'number' ? meta.internal_edges : 0;
  const sortedCounts = Object.entries(typeCounts).sort((a, b) => b[1] - a[1]);
  const isDomain = kind === 'domain_cluster';
  const canUnfold = groupByDomain || mapView !== 'normal';

  const unfold = () => {
    if (groupByDomain) setGroupByDomain(false);
    if (mapView !== 'normal') setMapView('normal');
  };

  const note = isDomain
    ? mapView === 'aggregate'
      ? 'Это не объект базы, а агрегат режима карты «Домены»: он собирает страницы, сайты и домен с одного адреса. Смысловые узлы (темы, проекты, персоны) остаются отдельными.'
      : 'Это не объект базы, а агрегат режима «Группировать по доменам»: он собирает страницы, сайты и домен с одного адреса. Смысловые узлы (темы, проекты, персоны) остаются отдельными.'
    : kind === 'community'
      ? 'Это не объект базы, а представление листа: сообщество Лувена (Louvain) объединяет связанные объекты по модульности графа. Состав и связи в базе не меняются.'
      : 'Это не объект базы, а представление листа: листовые страницы с единственной связью свёрнуты к своему соседу, чтобы разгрузить карту.';

  const membersLabel =
    kind === 'community'
      ? 'Объектов в сообществе'
      : kind === 'leaves'
        ? 'Страниц в группе'
        : 'Объектов в группе';

  return (
    <article className="dossier" aria-labelledby="dossier-title">
      <header className="dossier__header">
        <div className="dossier__eyebrow-row">
          <span className="dossier__type">
            <Layers size={14} aria-hidden="true" /> {label}
          </span>
          <Badge tone="muted">агрегат</Badge>
          {cluster.is_demo && <Badge tone="demo">демо</Badge>}
        </div>
        <h2 className="dossier__title" id="dossier-title">
          {cluster.title}
        </h2>
        <p className="dossier__lead">
          {cluster.description ||
            'Объекты листа, свёрнутые в один узел для обзора. Это представление карты, а не запись базы.'}
        </p>
      </header>

      <p className="notice notice--inline notice--plain">{note}</p>

      <dl className="meta-grid">
        {isDomain && (
          <MetaRow label="Домен">
            <span className="mono">{cluster.domain ?? cluster.title}</span>
          </MetaRow>
        )}
        {kind === 'community' && (
          <MetaRow label="Метод">
            Лувен (Louvain), модульность связей
          </MetaRow>
        )}
        {kind === 'leaves' && (
          <MetaRow label="Свёрнуто к">
            {typeof meta.parent_node_id === 'string'
              ? meta.parent_node_id.slice(0, 12)
              : 'изолированные страницы'}
          </MetaRow>
        )}
        <MetaRow label={membersLabel}>{membersTotal}</MetaRow>
        <MetaRow label="Внутренних связей свёрнуто">{internalEdges}</MetaRow>
        <MetaRow label="Связей между группами">{cluster.degree ?? 0}</MetaRow>
      </dl>

      {sortedCounts.length > 0 && (
        <div className="tag-row" aria-label="Состав группы по типам">
          {sortedCounts.map(([type, count]) => (
            <span key={type} className="tag">
              <span
                className={`node-dot node-dot--${type.toLowerCase()}`}
                aria-hidden="true"
              />
              {NODE_TYPE_LABELS[type as NodeType] ?? type}: {count}
            </span>
          ))}
        </div>
      )}

      <div className="btn-row">
        <button
          type="button"
          className="btn btn--sm"
          onClick={unfold}
          disabled={!canUnfold}
        >
          <UnfoldHorizontal size={14} aria-hidden="true" />
          {isDomain ? 'Развернуть домен на карте' : 'Показать обычный лист'}
        </button>
      </div>

      <section className="dossier-section" aria-labelledby="cluster-members-title">
        <div className="section-head">
          <h3 className="section-title" id="cluster-members-title">
            Участники группы
          </h3>
          <span className="section-note">{membersTotal}</span>
        </div>
        {members.length === 0 ? (
          <p className="hint">Состав группы не передан в агрегированном ответе.</p>
        ) : (
          <ul className="object-list">
            {members.map((member) => (
              <li key={member.id}>
                <button
                  type="button"
                  className="object-row"
                  onClick={() => selectNode(member.id)}
                  title={`Открыть досье: ${member.title}`}
                >
                  <span className={`object-row__icon node-dot--${member.type.toLowerCase()}`}>
                    <TypeIcon type={member.type} size={14} />
                  </span>
                  <span className="object-row__title">{member.title}</span>
                  <span className="object-row__degree">{nodeTypeLabel(member.type)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        {membersTotal > members.length && (
          <p className="hint">
            Показаны первые {members.length} из {membersTotal} участников. Верните обычный лист,
            чтобы увидеть все объекты на карте.
          </p>
        )}
        {members.length > 0 && (
          <p className="fine-print">
            Выбор участника откроет его досье. Если узел свёрнут в группу, в досье будет кнопка
            «Показать на карте».
          </p>
        )}
      </section>
    </article>
  );
}
