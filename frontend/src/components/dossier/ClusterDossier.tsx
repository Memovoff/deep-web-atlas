import { Layers, UnfoldHorizontal } from 'lucide-react';
import type { GraphNode, NodeType } from '../../api/types';
import { useAtlas } from '../../state/AtlasContext';
import { nodeTypeLabel, NODE_TYPE_LABELS } from '../../lib/labels';
import { Badge, MetaRow, TypeIcon } from '../ui';

interface ClusterMember {
  id: string;
  title: string;
  type: NodeType;
  url?: string | null;
  is_demo?: boolean;
}

/** Dossier for an aggregate domain cluster (only exists while grouping is on). */
export function ClusterDossier({ cluster }: { cluster: GraphNode }) {
  const { selectNode, setGroupByDomain, groupByDomain } = useAtlas();
  const meta = (cluster.meta ?? {}) as Record<string, unknown>;
  const members = Array.isArray(meta.members) ? (meta.members as ClusterMember[]) : [];
  const typeCounts =
    meta.type_counts && typeof meta.type_counts === 'object'
      ? (meta.type_counts as Record<string, number>)
      : {};
  const membersTotal = typeof meta.members_total === 'number' ? meta.members_total : members.length;
  const internalEdges = typeof meta.internal_edges === 'number' ? meta.internal_edges : 0;
  const sortedCounts = Object.entries(typeCounts).sort((a, b) => b[1] - a[1]);

  return (
    <article className="dossier" aria-labelledby="dossier-title">
      <header className="dossier__header">
        <div className="dossier__eyebrow-row">
          <span className="dossier__type">
            <Layers size={14} aria-hidden="true" /> Группа домена
          </span>
          <Badge tone="muted">агрегат</Badge>
          {cluster.is_demo && <Badge tone="demo">демо</Badge>}
        </div>
        <h2 className="dossier__title" id="dossier-title">
          {cluster.title}
        </h2>
        <p className="dossier__lead">
          {cluster.description ||
            'Страницы, сайты и домен одного адреса, свёрнутые в один узел для обзора.'}
        </p>
      </header>

      <p className="notice notice--inline notice--plain">
        Это не объект базы, а агрегат режима «Группировать по доменам»: он собирает страницы, сайты и
        домен с одного адреса. Смысловые узлы (темы, проекты, персоны) остаются отдельными.
      </p>

      <dl className="meta-grid">
        <MetaRow label="Домен">
          <span className="mono">{cluster.domain ?? cluster.title}</span>
        </MetaRow>
        <MetaRow label="Объектов в группе">{membersTotal}</MetaRow>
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
          onClick={() => setGroupByDomain(false)}
          disabled={!groupByDomain}
        >
          <UnfoldHorizontal size={14} aria-hidden="true" />
          Развернуть домен на карте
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
            Показаны первые {members.length} из {membersTotal} участников. Выключите группировку, чтобы
            увидеть все объекты на карте.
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
