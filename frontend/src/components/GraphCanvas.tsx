import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type Graph from 'graphology';
import Sigma from 'sigma';
import { Crosshair, Maximize2, Minus, Plus, TriangleAlert } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { buildAtlasGraph, sigmaStyleConfig, type XY } from '../lib/graphModel';
import { matchHighlightNodes } from '../lib/graphViews';
import type { GraphEdge } from '../api/types';

type CameraSnapshot = ReturnType<ReturnType<Sigma['getCamera']>['getState']>;

interface SelectionFocus {
  /** Selected objects (node / cluster / edge endpoints). */
  primary: Set<string>;
  /** Highlighted node keys including direct neighbours. */
  nodes: Set<string>;
  /** Highlighted edge keys (Graphology keys). */
  edges: Set<string>;
  /** Whether the rest of the sheet is dimmed (focus mode). */
  dim: boolean;
}

interface PendingFocus {
  kind: 'node' | 'pair';
  a: string;
  b?: string;
}

const MIN_RATIO = 0.22;
const MAX_RATIO = 3.2;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/**
 * Sigma.js v4 canvas with the "atlas spread" visual grammar:
 * real links are solid arrows, structure is dotted, semantic edges are dashed,
 * hypotheses are short oxide dashes. Camera and layout caches survive re-renders.
 */
export function GraphCanvas() {
  const atlas = useAtlas();
  const {
    mapGraph: data,
    theme,
    mode,
    workspaceId,
    selection,
    focusMode,
    setFocusMode,
    mapView,
    mapHighlight,
    viewRef,
    selectNode,
    selectEdge,
    selectCluster,
    clearSelection,
  } = atlas;

  const containerRef = useRef<HTMLDivElement>(null);
  const sigmaRef = useRef<Sigma | null>(null);
  const graphRef = useRef<Graph | null>(null);
  const edgeByKeyRef = useRef<Map<string, GraphEdge>>(new Map());
  const layoutsRef = useRef<Map<string, Map<string, XY>>>(new Map());
  const camerasRef = useRef<Map<string, CameraSnapshot>>(new Map());
  const scopeRef = useRef('');
  const selectionFocusRef = useRef<SelectionFocus | null>(null);
  const pendingFocusRef = useRef<PendingFocus | null>(null);
  const focusModeRef = useRef(focusMode);
  focusModeRef.current = focusMode;

  const highlightMatches = useMemo(
    () => matchHighlightNodes(data, mapHighlight),
    [data, mapHighlight],
  );
  const highlightQueryRef = useRef('');
  highlightQueryRef.current = mapHighlight.trim().toLowerCase();
  const highlightMatchesRef = useRef<Set<string>>(new Set());
  highlightMatchesRef.current = highlightMatches;

  // Latest callbacks for Sigma listeners, which are registered once per build.
  const handlersRef = useRef({ selectNode, selectEdge, selectCluster, clearSelection });
  handlersRef.current = { selectNode, selectEdge, selectCluster, clearSelection };

  const [zoom, setZoom] = useState(100);
  const [canvasError, setCanvasError] = useState<string | null>(null);

  const scopeKey = `${mode}:${workspaceId ?? 'global'}`;

  const computeFocus = useCallback((): SelectionFocus | null => {
    const graph = graphRef.current;
    const sel = selection;
    if (!graph || !sel) return null;
    const primary = new Set<string>();
    const nodes = new Set<string>();
    const edges = new Set<string>();
    const dim = focusMode;

    if (sel.kind === 'node' || sel.kind === 'cluster') {
      if (!graph.hasNode(sel.id)) return null;
      primary.add(sel.id);
      nodes.add(sel.id);
      graph.forEachEdge(sel.id, (edgeKey, _attrs, source, target) => {
        edges.add(edgeKey);
        nodes.add(source === sel.id ? target : source);
      });
    } else if (graph.hasEdge(sel.edgeKey)) {
      edges.add(sel.edgeKey);
      const source = graph.source(sel.edgeKey);
      const target = graph.target(sel.edgeKey);
      primary.add(source);
      primary.add(target);
      nodes.add(source);
      nodes.add(target);
    } else {
      // Edge selected from a dossier while the sheet is grouped or filtered:
      // highlight its endpoints if they are visible, never dim the whole sheet.
      const edge = edgeByKeyRef.current.get(sel.edgeKey);
      if (!edge) return null;
      for (const id of [edge.from_node_id, edge.to_node_id]) {
        if (graph.hasNode(id)) {
          primary.add(id);
          nodes.add(id);
        }
      }
      if (!nodes.size) return null;
    }
    return { primary, nodes, edges, dim };
  }, [selection, focusMode]);

  const animateCamera = useCallback((state: Partial<CameraSnapshot>, duration = 420) => {
    const sigma = sigmaRef.current;
    if (!sigma) return;
    const camera = sigma.getCamera();
    const options: { duration: number; easing?: 'quadraticInOut' } = prefersReducedMotion()
      ? { duration: 0 }
      : { duration, easing: 'quadraticInOut' };
    void camera.animate(state, options).catch(() => undefined);
  }, []);

  const centerOnFramed = useCallback(
    (x: number, y: number, maxRatio: number, animate: boolean, duration = 420) => {
      const sigma = sigmaRef.current;
      if (!sigma) return;
      const camera = sigma.getCamera();
      const ratio = Math.min(camera.getState().ratio, maxRatio);
      const next = { x, y, ratio };
      if (animate) animateCamera(next, duration);
      else camera.setState(next);
    },
    [animateCamera],
  );

  const focusNode = useCallback(
    (nodeId: string): boolean => {
      const sigma = sigmaRef.current;
      const graph = graphRef.current;
      if (!sigma || !graph || !graph.hasNode(nodeId)) {
        pendingFocusRef.current = { kind: 'node', a: nodeId };
        return false;
      }
      pendingFocusRef.current = null;
      if (!focusModeRef.current) return true;
      const attrs = graph.getNodeAttributes(nodeId) as { x?: number; y?: number };
      const framed = sigma.graphToFramedGraph({ x: Number(attrs.x) || 0, y: Number(attrs.y) || 0 });
      centerOnFramed(framed.x, framed.y, 0.68, true);
      return true;
    },
    [centerOnFramed],
  );

  const focusPair = useCallback(
    (a: string, b: string): boolean => {
      const sigma = sigmaRef.current;
      const graph = graphRef.current;
      if (!sigma || !graph || !graph.hasNode(a) || !graph.hasNode(b)) {
        pendingFocusRef.current = { kind: 'pair', a, b };
        return false;
      }
      pendingFocusRef.current = null;
      if (!focusModeRef.current) return true;
      const pa = graph.getNodeAttributes(a) as { x?: number; y?: number };
      const pb = graph.getNodeAttributes(b) as { x?: number; y?: number };
      const fa = sigma.graphToFramedGraph({ x: Number(pa.x) || 0, y: Number(pa.y) || 0 });
      const fb = sigma.graphToFramedGraph({ x: Number(pb.x) || 0, y: Number(pb.y) || 0 });
      centerOnFramed((fa.x + fb.x) / 2, (fa.y + fb.y) / 2, 0.78, true);
      return true;
    },
    [centerOnFramed],
  );

  // Imperative camera API for the rest of the UI (bottom bar, empty states).
  useEffect(() => {
    viewRef.current = {
      zoomIn: () => {
        const camera = sigmaRef.current?.getCamera();
        if (camera) animateCamera({ ratio: camera.getState().ratio / 1.4 }, 220);
      },
      zoomOut: () => {
        const camera = sigmaRef.current?.getCamera();
        if (camera) animateCamera({ ratio: camera.getState().ratio * 1.4 }, 220);
      },
      fit: () => animateCamera({ x: 0.5, y: 0.5, angle: 0, ratio: 1 }),
      focusNode,
      focusPair,
    };
    return () => {
      viewRef.current = null;
    };
  }, [animateCamera, focusNode, focusPair, viewRef]);

  // ------------------------------------------------------------ build Sigma
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !data) {
      if (container) container.replaceChildren();
      graphRef.current = null;
      edgeByKeyRef.current = new Map();
      return undefined;
    }

    setCanvasError(null);
    let positions = layoutsRef.current.get(scopeKey);
    if (!positions) {
      positions = new Map<string, XY>();
      layoutsRef.current.set(scopeKey, positions);
    }
    const built = buildAtlasGraph({
      data,
      theme,
      positions,
      degreeHeatmap: mapView === 'degree',
    });
    graphRef.current = built.graph;
    edgeByKeyRef.current = built.edgeByKey;

    // On phones the plate is narrow: tighter padding and sparser captions keep it readable.
    const compact = container.clientWidth > 0 && container.clientWidth < 560;
    const style = sigmaStyleConfig(theme, compact);
    let sigma: Sigma;
    try {
      sigma = new Sigma(built.graph, container, {
        primitives: style.primitives,
        styles: style.styles,
        settings: {
          autoRescale: true,
          autoRescaleContent: 'nodes',
          itemSizesReference: 'positions',
          stagePadding: compact ? 64 : 84,
          allowInvalidContainer: true,
          enableNodeDrag: false,
          enableEdgeEvents: true,
          edgePickingPadding: 11,
          nodePickingPadding: 3,
          enableCameraRotation: false,
          renderEdgeLabels: false,
          hideEdgesOnMove: false,
          hideLabelsOnMove: false,
          // Sigma allows ceil(density / ratio^2) labels per grid cell, so the cell size
          // (not the sub-1 density) controls how many captions appear at the fitted zoom.
          labelDensity: 0.58,
          labelGridCellSize: compact ? 168 : 112,
          labelRenderedSizeThreshold: 3,
          minCameraRatio: MIN_RATIO,
          maxCameraRatio: MAX_RATIO,
        },
        nodeReducer: (key, nodeData) => {
          const out: Record<string, unknown> = {};
          const attrs = nodeData as unknown as Record<string, unknown>;
          const compareStatus = attrs.compareStatus as string | null | undefined;
          if (attrs.isGhost && (compareStatus === 'added' || compareStatus === 'removed')) {
            out.labelVisibility = 'visible';
            out.zIndex = 2;
            out.opacity = 0.9;
          }
          const highlightActive =
            highlightQueryRef.current.length > 0 && highlightMatchesRef.current.size > 0;
          const isHighlighted = highlightMatchesRef.current.has(key);
          if (highlightActive) {
            if (isHighlighted) {
              out.zIndex = 4;
              out.labelVisibility = 'visible';
              out.opacity = 1;
              out.size = nodeData.size * 1.14;
            } else {
              out.opacity = 0.12;
              out.labelVisibility = 'hidden';
              out.zIndex = 0;
            }
          }
          const focus = selectionFocusRef.current;
          if (!focus) return out;
          if (focus.primary.has(key)) {
            return {
              ...out,
              zIndex: 5,
              labelVisibility: 'visible' as const,
              opacity: 1,
              size: nodeData.size * 1.18,
            };
          }
          if (focus.nodes.has(key)) {
            return focus.dim
              ? { ...out, zIndex: 2, opacity: 1, labelVisibility: 'visible' as const }
              : { ...out, zIndex: 1 };
          }
          if (focus.dim) {
            return { ...out, opacity: 0.14, labelVisibility: 'hidden' as const, zIndex: 0 };
          }
          return out;
        },
        edgeReducer: (key, edgeData) => {
          const out: Record<string, unknown> = {};
          const attrs = edgeData as unknown as Record<string, unknown>;
          const compareStatus = attrs.compareStatus as string | null | undefined;
          if (attrs.isGhost) out.opacity = 0.78;
          if (compareStatus === 'added' || compareStatus === 'removed') {
            out.opacity = 0.92;
            out.zIndex = 2;
          }
          const highlightActive =
            highlightQueryRef.current.length > 0 && highlightMatchesRef.current.size > 0;
          if (highlightActive) {
            const source = graphRef.current?.source(key);
            const target = graphRef.current?.target(key);
            const touches = Boolean(
              (source && highlightMatchesRef.current.has(source)) ||
                (target && highlightMatchesRef.current.has(target)),
            );
            if (touches) {
              out.opacity = 1;
              out.zIndex = 4;
            } else {
              out.opacity = Math.min(Number(out.opacity ?? 1), 0.08);
              out.zIndex = 0;
            }
          }
          const focus = selectionFocusRef.current;
          if (!focus) return out;
          if (focus.edges.has(key)) {
            return { ...out, opacity: 1, size: edgeData.size * 1.3, zIndex: 5 };
          }
          if (focus.dim) {
            return { ...out, opacity: 0.07, zIndex: 0 };
          }
          return out;
        },
      });
    } catch (error) {
      console.error('Sigma initialisation failed', error);
      setCanvasError('WebGL-карта недоступна в этом браузере. Объекты доступны списком во вкладке «Слои».');
      return undefined;
    }

    sigmaRef.current = sigma;
    scopeRef.current = scopeKey;

    const camera = sigma.getCamera();
    const saved = camerasRef.current.get(scopeKey);
    if (saved) camera.setState(saved);

    // Consume a focus request that arrived while the sheet was rebuilding.
    const pending = pendingFocusRef.current;
    if (pending) {
      const hasAll =
        built.graph.hasNode(pending.a) && (pending.kind === 'node' || built.graph.hasNode(pending.b ?? ''));
      if (hasAll) {
        const toFramed = (id: string) => {
          const attrs = built.graph.getNodeAttributes(id) as { x?: number; y?: number };
          return sigma.graphToFramedGraph({ x: Number(attrs.x) || 0, y: Number(attrs.y) || 0 });
        };
        const fa = toFramed(pending.a);
        const target =
          pending.kind === 'pair' && pending.b
            ? (() => {
                const fb = toFramed(pending.b);
                return { x: (fa.x + fb.x) / 2, y: (fa.y + fb.y) / 2, maxRatio: 0.78 };
              })()
            : { x: fa.x, y: fa.y, maxRatio: 0.68 };
        const current = camera.getState();
        camera.setState({
          x: target.x,
          y: target.y,
          ratio: Math.min(current.ratio, target.maxRatio),
        });
        pendingFocusRef.current = null;
      }
    }

    const publishZoom = () => {
      const pct = Math.round(100 / Math.max(0.01, camera.getState().ratio));
      setZoom((previous) => (previous === pct ? previous : pct));
    };
    publishZoom();
    camera.on('updated', publishZoom);

    sigma.on('clickNode', ({ node }) => {
      const attrs = built.graph.getNodeAttributes(node) as {
        nodeType?: string;
        isGhost?: boolean;
      };
      // Comparison placeholders (URLs without a stored node) have no dossier.
      if (attrs.isGhost && node.startsWith('compare:')) return;
      if (attrs.nodeType === 'CLUSTER' || node.startsWith('cluster:')) {
        handlersRef.current.selectCluster(node);
      } else {
        handlersRef.current.selectNode(node);
      }
    });
    sigma.on('clickEdge', ({ edge }) => {
      const edgeRecord = built.edgeByKey.get(edge);
      if (!edgeRecord) return;
      // Synthetic comparison links are visual deltas, not stored edges.
      if (edgeRecord.id.startsWith('compare-link')) return;
      handlersRef.current.selectEdge(edgeRecord);
    });
    sigma.on('clickStage', () => {
      pendingFocusRef.current = null;
      handlersRef.current.clearSelection();
    });
    sigma.on('doubleClickNode', ({ node }) => {
      const attrs = built.graph.getNodeAttributes(node) as { x?: number; y?: number };
      const framed = sigma.graphToFramedGraph({ x: Number(attrs.x) || 0, y: Number(attrs.y) || 0 });
      centerOnFramed(framed.x, framed.y, 0.48, true, 500);
    });

    // Sigma only listens to window resize; panels change the canvas size without it.
    let resizeFrame = 0;
    const observer =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            window.cancelAnimationFrame(resizeFrame);
            resizeFrame = window.requestAnimationFrame(() => {
              if (sigmaRef.current !== sigma) return;
              try {
                sigma.resize();
              } catch {
                // A hidden or zero-sized container can reject a resize; the next one will recover.
              }
            });
          })
        : null;
    observer?.observe(container);

    const refreshWhenFontsReady = () => {
      const fonts = (document as Document & { fonts?: FontFaceSet }).fonts;
      fonts?.ready
        .then(() => {
          if (sigmaRef.current === sigma) sigma.refresh();
        })
        .catch(() => undefined);
    };
    refreshWhenFontsReady();

    return () => {
      window.cancelAnimationFrame(resizeFrame);
      observer?.disconnect();
      try {
        camerasRef.current.set(scopeKey, sigma.getCamera().getState());
      } catch {
        // Camera may already be torn down.
      }
      if (sigmaRef.current === sigma) sigmaRef.current = null;
      if (graphRef.current === built.graph) graphRef.current = null;
      sigma.kill();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- callbacks are read through refs
  }, [data, theme, scopeKey, centerOnFramed, mapView]);

  // Re-evaluate the selection and search highlight after the sheet changed.
  useEffect(() => {
    selectionFocusRef.current = computeFocus();
    const sigma = sigmaRef.current;
    if (sigma) sigma.refresh();
  }, [computeFocus, data, theme, mapHighlight]);

  // While the sheet is rebuilt for a new scope, keep the focus cache in sync.
  useEffect(() => {
    if (!data) {
      selectionFocusRef.current = null;
    }
  }, [data]);

  const hasCanvas = Boolean(data && data.nodes.length > 0 && !canvasError);

  if (canvasError) {
    return (
      <div className="graph-error" role="alert">
        <TriangleAlert size={22} aria-hidden="true" />
        <p>{canvasError}</p>
        <button type="button" className="btn btn--sm" onClick={() => atlas.openLeftTab('layers')}>
          Открыть список объектов
        </button>
      </div>
    );
  }

  return (
    <div className="graph-host">
      <div
        ref={containerRef}
        className="graph-canvas"
        role="img"
        aria-label={
          data
            ? `Интерактивная карта связей: ${data.nodes.length} объектов, ${data.edges.length} связей. Список объектов доступен во вкладке «Слои».`
            : 'Интерактивная карта связей'
        }
      />
      {hasCanvas && (
        <div className="map-controls" role="group" aria-label="Масштаб и вид карты">
          <button
            type="button"
            className="map-controls__btn"
            onClick={() => {
              const camera = sigmaRef.current?.getCamera();
              if (camera) animateCamera({ ratio: camera.getState().ratio / 1.4 }, 220);
            }}
            aria-label="Приблизить"
            title="Приблизить"
          >
            <Plus size={16} aria-hidden="true" />
          </button>
          <output className="map-controls__zoom" aria-label={`Масштаб ${zoom} процентов`}>
            {zoom}%
          </output>
          <button
            type="button"
            className="map-controls__btn"
            onClick={() => {
              const camera = sigmaRef.current?.getCamera();
              if (camera) animateCamera({ ratio: camera.getState().ratio * 1.4 }, 220);
            }}
            aria-label="Отдалить"
            title="Отдалить"
          >
            <Minus size={16} aria-hidden="true" />
          </button>
          <span className="map-controls__rule" aria-hidden="true" />
          <button
            type="button"
            className="map-controls__btn"
            onClick={() => animateCamera({ x: 0.5, y: 0.5, angle: 0, ratio: 1 })}
            aria-label="Показать весь лист"
            title="Показать весь лист"
          >
            <Maximize2 size={15} aria-hidden="true" />
          </button>
          <button
            type="button"
            className={`map-controls__btn ${focusMode ? 'is-active' : ''}`}
            onClick={() => setFocusMode(!focusMode)}
            aria-pressed={focusMode}
            aria-label="Фокус на выбранном"
            title={
              focusMode
                ? 'Фокус включён: выбранный объект и его окружение подсвечиваются, остальное приглушается'
                : 'Фокус выключен: карта не приглушает остальные объекты'
            }
          >
            <Crosshair size={15} aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}
