import { ArrowLeft, Compass, PanelRightClose, RotateCcw, TriangleAlert } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { clusterKindLabel } from '../lib/labels';
import { DossierEmpty } from './dossier/DossierEmpty';
import { NodeDossier } from './dossier/NodeDossier';
import { EdgeDossier } from './dossier/EdgeDossier';
import { ClusterDossier } from './dossier/ClusterDossier';

function DetailSkeleton() {
  return (
    <div className="dossier dossier--skeleton" aria-busy="true" aria-label="Загружаем досье">
      <span className="skeleton-line skeleton-line--short" />
      <span className="skeleton-line skeleton-line--title" />
      <span className="skeleton-line" />
      <span className="skeleton-line skeleton-line--medium" />
      <div className="skeleton-grid">
        <span className="skeleton-line" />
        <span className="skeleton-line" />
        <span className="skeleton-line" />
        <span className="skeleton-line" />
      </div>
      <span className="skeleton-line" />
      <span className="skeleton-line skeleton-line--medium" />
    </div>
  );
}

/** Right panel: dossier of the selected node, edge or domain cluster. */
export function RightPanel() {
  const atlas = useAtlas();
  const {
    selection,
    nodeDetail,
    edgeDetail,
    detailLoading,
    detailError,
    graph,
    mapGraph,
    mode,
    workspaceId,
    canGoBack,
    goBack,
    closeRight,
    clearSelection,
    reloadDetail,
  } = atlas;

  const nodeDetailMatches =
    selection?.kind === 'node' && nodeDetail?.node.id === selection.id ? nodeDetail : null;
  const edgeDetailMatches =
    selection?.kind === 'edge' && edgeDetail?.edge.id === selection.id ? edgeDetail : null;
  const cluster =
    selection?.kind === 'cluster'
      ? (mapGraph?.nodes.find((node) => node.id === selection.id) ??
        graph?.nodes.find((node) => node.id === selection.id) ??
        null)
      : null;

  const hasDetail = Boolean(nodeDetailMatches || edgeDetailMatches || cluster);
  const hasSelection = Boolean(selection);

  return (
    <aside id="right-panel" className="panel panel--right" aria-label="Досье объекта">
      <header className="panel__head panel__head--right">
        <div>
          <p className="eyebrow">Досье объекта</p>
          <h2 className="panel__title">
            {selection?.kind === 'edge'
              ? 'Связь и провенанс'
              : selection?.kind === 'cluster'
                ? clusterKindLabel(cluster?.meta?.kind)
                : 'Карточка объекта'}
          </h2>
        </div>
        <div className="panel__head-actions">
          {hasSelection && (
            <button
              type="button"
              className="btn btn--ghost btn--sm panel__back"
              onClick={goBack}
              disabled={!canGoBack}
              title={canGoBack ? 'Вернуться к предыдущему объекту' : 'История переходов пуста'}
            >
              <ArrowLeft size={14} aria-hidden="true" />
              Назад
            </button>
          )}
          <button
            type="button"
            className="iconbtn"
            onClick={closeRight}
            aria-label="Свернуть досье"
            title="Свернуть досье"
          >
            <PanelRightClose size={17} aria-hidden="true" />
          </button>
        </div>
      </header>

      <div className="panel__body" tabIndex={0}>
        {!selection && <DossierEmpty />}

        {selection?.kind === 'cluster' &&
          (cluster ? (
            <ClusterDossier
              key={`${mode}:${workspaceId ?? ''}:${cluster.id}`}
              cluster={cluster}
            />
          ) : (
            <div className="dossier dossier--empty">
              <div className="dossier-empty__intro">
                <span className="dossier-empty__emblem" aria-hidden="true">
                  <Compass size={26} />
                </span>
                <h2 className="dossier__title dossier__title--empty">Группа не на листе</h2>
                <p>
                  Режим группировки сменён или группа скрыта фильтром. Разверните объекты на карте
                  или выберите другой узел.
                </p>
                <button type="button" className="btn btn--sm" onClick={clearSelection}>
                  Снять выделение
                </button>
              </div>
            </div>
          ))}

        {selection && selection.kind !== 'cluster' && (
          <>
            {nodeDetailMatches && (
              <NodeDossier
                key={`${mode}:${workspaceId ?? ''}:${nodeDetailMatches.node.id}`}
                detail={nodeDetailMatches}
              />
            )}
            {edgeDetailMatches && (
              <EdgeDossier
                key={`${edgeDetailMatches.workspace?.id ?? ''}:${edgeDetailMatches.edge.id}`}
                detail={edgeDetailMatches}
              />
            )}
            {!hasDetail && (detailLoading || !detailError) && <DetailSkeleton />}
            {!hasDetail && !detailLoading && detailError && (
              <div className="dossier dossier--empty">
                <div className="dossier-empty__intro">
                  <span className="dossier-empty__emblem" aria-hidden="true">
                    <TriangleAlert size={24} />
                  </span>
                  <h2 className="dossier__title dossier__title--empty">Не удалось открыть объект</h2>
                  <p>{detailError}</p>
                  <div className="btn-row">
                    <button type="button" className="btn btn--sm btn--primary" onClick={reloadDetail}>
                      <RotateCcw size={14} aria-hidden="true" /> Повторить
                    </button>
                    <button type="button" className="btn btn--sm" onClick={clearSelection}>
                      Снять выделение
                    </button>
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
