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

type GraphPalette = {
  paper: string;
  node: Record<NodeType, string>;
  edge: Record<EdgeStyle, string>;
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
  },
};

export function nodeColor(type: NodeType, theme: Theme): string {
  return GRAPH_PALETTES[theme].node[type] ?? '#888888';
}

export function edgeColor(style: EdgeStyle, theme: Theme): string {
  return GRAPH_PALETTES[theme].edge[style] ?? '#888888';
}
