/** Imperative camera API exposed by GraphCanvas through AtlasContext. */
export interface GraphViewApi {
  zoomIn: () => void;
  zoomOut: () => void;
  fit: () => void;
  /** Centers the camera on a graph node. Returns false when the node is not on the current sheet. */
  focusNode: (nodeId: string) => boolean;
  /** Centers on a point given by the average of two node positions (used for edges). */
  focusPair: (a: string, b: string) => boolean;
}
