import type { EdgeStyle, EdgeType, JobStatus, NodeType, Theme, VerificationStatus } from '../api/types';

export const FILTERABLE_NODE_TYPES: NodeType[] = [
  'DOMAIN',
  'WEBSITE',
  'PAGE',
  'PROJECT',
  'ORGANIZATION',
  'COMMUNITY',
  'TOPIC',
  'PERSON',
];

export const EDGE_TYPES: EdgeType[] = [
  'LINKS_TO',
  'SAME_DOMAIN',
  'MENTIONS',
  'ABOUT',
  'AUTHORED_BY',
  'REFERENCES',
  'RELATED_TO',
  'HYPOTHESIS',
];

export const EDGE_STYLES: EdgeStyle[] = ['link', 'structural', 'semantic', 'hypothesis'];

/** Maps a visual edge style back to the API's edge type filter values. */
export const STYLE_TO_EDGE_TYPES: Record<EdgeStyle, EdgeType[]> = {
  link: ['LINKS_TO'],
  structural: ['SAME_DOMAIN'],
  semantic: ['MENTIONS', 'ABOUT', 'AUTHORED_BY', 'REFERENCES', 'RELATED_TO'],
  hypothesis: ['HYPOTHESIS'],
};

export const NODE_TYPE_LABELS: Record<NodeType, string> = {
  DOMAIN: 'Домен',
  WEBSITE: 'Сайт',
  PAGE: 'Страница',
  PROJECT: 'Проект',
  ORGANIZATION: 'Организация',
  COMMUNITY: 'Сообщество',
  TOPIC: 'Тема',
  PERSON: 'Персона',
  CLUSTER: 'Группа домена',
};

export const EDGE_TYPE_LABELS: Record<EdgeType, string> = {
  LINKS_TO: 'Гиперссылка',
  SAME_DOMAIN: 'Тот же домен',
  MENTIONS: 'Упоминание',
  ABOUT: 'Посвящено теме',
  AUTHORED_BY: 'Автор',
  REFERENCES: 'Цитирует',
  RELATED_TO: 'Связано с',
  HYPOTHESIS: 'Гипотеза',
};

export const EDGE_STYLE_LABELS: Record<EdgeStyle, string> = {
  link: 'Реальная ссылка',
  structural: 'Структура домена',
  semantic: 'Смысловая связь',
  hypothesis: 'Гипотеза',
};

/** Compact names for the footnote legend. */
export const EDGE_STYLE_SHORT: Record<EdgeStyle, string> = {
  link: 'Ссылка',
  structural: 'Структура',
  semantic: 'Смысл',
  hypothesis: 'Гипотеза',
};

export const EDGE_STYLE_HINTS: Record<EdgeStyle, string> = {
  link: 'Найденная в HTML ссылка между страницами. Подтверждена первоисточником.',
  structural: 'Техническая привязка страницы к домену, не гиперссылка.',
  semantic: 'Смысловая связь: добавлена вручную или извлечена из контекста. Требует проверки.',
  hypothesis: 'Предположение (человека или AI). Не является доказанным фактом.',
};

export const STATUS_LABELS: Record<VerificationStatus, string> = {
  confirmed: 'Подтверждено',
  unverified: 'Не проверено',
  hypothesis: 'Гипотеза',
  rejected: 'Отклонено',
};

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  queued: 'В очереди',
  running: 'Идёт обход',
  paused: 'Пауза',
  completed: 'Завершён',
  failed: 'Ошибка',
  cancelled: 'Отменён',
};

export const ROLE_LABELS: Record<string, string> = {
  seed: 'Стартовая страница',
  discovered: 'Найдено обходом',
  manual: 'Добавлено вручную',
  saved: 'Сохранено из атласа',
  saved_from_global: 'Сохранено из атласа',
};

export const METHOD_LABELS: Record<string, string> = {
  html_anchor: 'HTML-ссылка',
  redirect: 'Редирект',
  structural: 'Структурная связь',
  manual: 'Добавлено вручную',
  search_provider: 'Веб-поиск',
  ai_analysis: 'AI-анализ (гипотеза)',
  ai_inferred: 'AI-анализ (гипотеза)',
  demo: 'Синтетический демо-набор',
};

export const SOURCE_KIND_LABELS: Record<string, string> = {
  crawl: 'Обход',
  manual_url: 'URL вручную',
  search: 'Веб-поиск',
  ai: 'AI-анализ',
  demo: 'Демо-источник',
};

export function nodeTypeLabel(type: string): string {
  return NODE_TYPE_LABELS[type as NodeType] ?? type;
}

export function edgeTypeLabel(type: string): string {
  return EDGE_TYPE_LABELS[type as EdgeType] ?? type;
}

export function edgeStyleLabel(style: string): string {
  return EDGE_STYLE_LABELS[style as EdgeStyle] ?? style;
}

export function statusLabel(status: string): string {
  return STATUS_LABELS[status as VerificationStatus] ?? status;
}

export function jobStatusLabel(status: string): string {
  return JOB_STATUS_LABELS[status as JobStatus] ?? status;
}

export function roleLabel(role: string | null | undefined): string {
  if (!role) return '—';
  return ROLE_LABELS[role] ?? role;
}

export function methodLabel(method: string): string {
  return METHOD_LABELS[method] ?? method;
}

export function sourceKindLabel(kind: string): string {
  return SOURCE_KIND_LABELS[kind] ?? kind;
}

export const AVAILABILITY_LABELS: Record<string, string> = {
  available: 'доступна',
  not_modified: 'без изменений (304)',
  not_found: 'не найдена (404)',
  gone: 'удалена (410)',
  blocked: 'заблокирована',
  temporary_error: 'временная ошибка',
  not_checked: 'не проверялась',
};

export const FRESHNESS_LABELS: Record<string, string> = {
  current: 'актуальна',
  stale: 'устарела',
  removed: 'удалена',
  unknown: 'неизвестно',
};

export const SNAPSHOT_OUTCOME_LABELS: Record<string, string> = {
  fetched: 'загружена',
  not_modified: '304 · не изменялась',
  error: 'ошибка проверки',
  skipped: 'пропущена',
};

export const COMPARE_STATUS_LABELS: Record<string, string> = {
  added: 'добавлено',
  changed: 'изменено',
  removed: 'удалено (404/410)',
  unchanged: 'без изменений',
  not_checked: 'не проверено',
};

export const COMPARE_FIELD_LABELS: Record<string, string> = {
  content_hash: 'содержимое',
  title: 'заголовок',
  description: 'описание',
  canonical_url: 'канонический URL',
  http_status: 'HTTP-статус',
  language: 'язык',
  etag: 'ETag',
  last_modified: 'Last-Modified',
  meta: 'метаданные',
};

export const STALE_REASON_LABELS: Record<string, string> = {
  source_content_changed: 'источник изменился после обнаружения связи',
  source_unavailable: 'источник недоступен (404/410)',
};

export const REVIEW_ACTION_LABELS: Record<string, string> = {
  status_change: 'смена статуса',
  batch_status_change: 'пакетная смена статуса',
  batch_comment: 'пакетный комментарий',
  created_ai_hypothesis: 'создана AI-гипотеза',
};

export const SNAPSHOT_META_LABELS: Record<string, string> = {
  content_changed: 'содержимое изменилось',
  not_modified: 'ответ 304 Not Modified',
  redirect: 'редирект',
  duplicate: 'дубликат',
  task_outcome: 'исход задачи',
};

export function availabilityLabel(value: string | null | undefined): string {
  if (!value) return '—';
  return AVAILABILITY_LABELS[value] ?? value;
}

export function freshnessLabel(value: string | null | undefined): string {
  if (!value) return '—';
  return FRESHNESS_LABELS[value] ?? value;
}

export function snapshotOutcomeLabel(value: string | null | undefined): string {
  if (!value) return '—';
  return SNAPSHOT_OUTCOME_LABELS[value] ?? value;
}

export function compareStatusLabel(value: string | null | undefined): string {
  if (!value) return '—';
  return COMPARE_STATUS_LABELS[value] ?? value;
}

export function staleReasonLabel(value: string | null | undefined): string {
  if (!value) return '';
  return STALE_REASON_LABELS[value] ?? value;
}

export function reviewActionLabel(value: string | null | undefined): string {
  if (!value) return '—';
  return REVIEW_ACTION_LABELS[value] ?? value;
}

export function clusterKindLabel(kind: unknown): string {
  if (kind === 'community') return 'Сообщество';
  if (kind === 'leaves') return 'Свёрнутые листья';
  return 'Группа домена';
}

type GraphPalette = {
  paper: string;
  node: Record<NodeType, string>;
  edge: Record<EdgeStyle, string>;
  compare: Record<'added' | 'changed' | 'removed' | 'not_checked' | 'unchanged', string>;
  degree: { low: string; mid: string; high: string };
};

/** Canvas colors for Sigma (WebGL cannot read CSS custom properties). */
export const GRAPH_PALETTES: Record<Theme, GraphPalette> = {
  day: {
    paper: '#f1ece1',
    node: {
      DOMAIN: '#3d5a73',
      WEBSITE: '#2c7480',
      PAGE: '#8d8b7f',
      PROJECT: '#a47527',
      ORGANIZATION: '#7b4a33',
      COMMUNITY: '#58733f',
      TOPIC: '#1e6f63',
      PERSON: '#8e3b56',
      CLUSTER: '#2b3743',
    },
    edge: {
      link: '#1e6f63',
      structural: '#9b9384',
      semantic: '#a47527',
      hypothesis: '#b8432a',
    },
    compare: {
      added: '#1e6f63',
      changed: '#a47527',
      removed: '#b8432a',
      not_checked: '#3c5870',
      unchanged: '#8d8b7f',
    },
    degree: { low: '#b9c7b8', mid: '#a47527', high: '#b8432a' },
  },
  night: {
    paper: '#121a22',
    node: {
      DOMAIN: '#7ea3c4',
      WEBSITE: '#62b3bf',
      PAGE: '#a3a498',
      PROJECT: '#d3a052',
      ORGANIZATION: '#bd866c',
      COMMUNITY: '#94b377',
      TOPIC: '#4fb3a3',
      PERSON: '#d07d97',
      CLUSTER: '#d7cfbf',
    },
    edge: {
      link: '#59b9a8',
      structural: '#5e6c78',
      semantic: '#d3a052',
      hypothesis: '#e37760',
    },
    compare: {
      added: '#64c2b0',
      changed: '#d7a755',
      removed: '#e9876f',
      not_checked: '#8cb0d2',
      unchanged: '#a3a498',
    },
    degree: { low: '#3c5870', mid: '#d3a052', high: '#e37760' },
  },
};

export function nodeColor(type: NodeType, theme: Theme): string {
  return GRAPH_PALETTES[theme].node[type] ?? '#888888';
}

export function edgeColor(style: EdgeStyle, theme: Theme): string {
  return GRAPH_PALETTES[theme].edge[style] ?? '#888888';
}

export function compareColor(status: string, theme: Theme): string | null {
  const palette = GRAPH_PALETTES[theme].compare as Record<string, string>;
  return palette[status] ?? null;
}

function parseHex(hex: string): [number, number, number] {
  const value = hex.replace('#', '');
  const full =
    value.length === 3
      ? value
          .split('')
          .map((char) => char + char)
          .join('')
      : value;
  return [
    Number.parseInt(full.slice(0, 2), 16),
    Number.parseInt(full.slice(2, 4), 16),
    Number.parseInt(full.slice(4, 6), 16),
  ];
}

function mixHex(from: string, to: string, t: number): string {
  const a = parseHex(from);
  const b = parseHex(to);
  const clamped = Math.max(0, Math.min(1, t));
  const channel = (index: number) =>
    Math.round(a[index] + (b[index] - a[index]) * clamped)
      .toString(16)
      .padStart(2, '0');
  return `#${channel(0)}${channel(1)}${channel(2)}`;
}

/** Three-stop degree scale (low → mid → high) shared by canvas and legend. */
export function degreeColor(degree: number, maxDegree: number, theme: Theme): string {
  const { low, mid, high } = GRAPH_PALETTES[theme].degree;
  const t = maxDegree > 0 ? Math.max(0, Math.min(1, degree / maxDegree)) : 0;
  return t <= 0.5 ? mixHex(low, mid, t * 2) : mixHex(mid, high, (t - 0.5) * 2);
}
