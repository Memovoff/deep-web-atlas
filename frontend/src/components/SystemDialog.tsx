import { useEffect, useRef } from 'react';
import { Activity, Database, LoaderCircle, RefreshCw, X } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { formatDateTime, relativeTime } from '../lib/format';
import { Badge, type BadgeTone } from './ui';

const HEALTH_LABELS: Record<string, string> = {
  healthy: 'в норме',
  degraded: 'деградация',
  unavailable: 'недоступно',
  disabled: 'выключено',
};

const HEALTH_TONE: Record<string, BadgeTone> = {
  healthy: 'confirmed',
  degraded: 'unverified',
  unavailable: 'rejected',
  disabled: 'muted',
};

const COMPONENT_LABELS: Record<string, string> = {
  backend: 'API',
  database: 'База данных',
  redis: 'Redis',
  worker: 'Обработчик обхода',
  scheduler: 'Планировщик',
};

const METRIC_LABELS: [string, string][] = [
  ['pages_fetched_total', 'Страниц загружено'],
  ['pages_failed_total', 'Ошибок страниц'],
  ['not_modified_total', 'Ответов 304'],
  ['pages_changed_total', 'Страниц изменилось'],
  ['snapshots_created_total', 'Создано снимков'],
  ['crawls_finished_total', 'Обходов завершено'],
  ['http_4xx_total', 'HTTP 4xx'],
  ['http_5xx_total', 'HTTP 5xx'],
  ['timeouts_total', 'Таймаутов'],
  ['robots_failures_total', 'Отказов robots.txt'],
  ['nodes_created_total', 'Создано узлов'],
  ['edges_created_total', 'Создано связей'],
  ['conditional_requests_total', 'Условных запросов'],
];

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function healthLabel(value: unknown): string {
  return HEALTH_LABELS[String(value)] ?? String(value ?? '—');
}

function healthTone(value: unknown): BadgeTone {
  return HEALTH_TONE[String(value)] ?? 'muted';
}

function componentDetail(key: string, component: Record<string, unknown> | undefined): string {
  if (!component) return '';
  if (key === 'database' && typeof component.engine === 'string') return component.engine;
  if (key === 'redis') {
    if (component.status === 'disabled') return 'Redis отключён в настройках';
    if (component.connected) {
      return `очередь ${String(component.queue_length ?? 0)} · в обработке ${String(
        component.processing_length ?? 0,
      )}`;
    }
    return component.error ? `ошибка: ${String(component.error)}` : 'нет соединения';
  }
  if (key === 'worker') {
    const parts: string[] = [];
    if (typeof component.mode === 'string') parts.push(`режим ${component.mode}`);
    if (typeof component.detail === 'string') parts.push(component.detail);
    if (typeof component.heartbeat_age_s === 'number') {
      parts.push(`heartbeat ${component.heartbeat_age_s} с назад`);
    }
    return parts.join(' · ');
  }
  if (key === 'scheduler') {
    if (component.status === 'disabled') return 'выключен в настройках';
    return `ожидают запуска: ${String(component.due ?? 0)}`;
  }
  return '';
}

/** System/capability dialog: honest account of what is configured, limited and excluded. */
export function SystemDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { system, systemError, refreshSystem, graph, system: sys } = useAtlas();
  const panelRef = useRef<HTMLDivElement>(null);
  const previousFocus = useRef<Element | null>(null);

  useEffect(() => {
    if (!open) return undefined;
    previousFocus.current = document.activeElement;
    panelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const panel = panelRef.current;
      if (!panel) return;
      const focusable = Array.from(
        panel.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
      if (focusable.length === 0) {
        event.preventDefault();
        panel.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (!panel.contains(active)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      } else if (event.shiftKey && (active === first || active === panel)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      const previous = previousFocus.current;
      if (previous instanceof HTMLElement && document.contains(previous)) previous.focus();
    };
  }, [open, onClose]);

  if (!open) return null;

  const meta = graph?.meta;
  const coverage = meta?.coverage_statement ?? sys?.coverage_statement;

  return (
    <div
      className="modal"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="modal__panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="system-dialog-title"
        tabIndex={-1}
        ref={panelRef}
      >
        <div className="modal__head">
          <div>
            <p className="eyebrow">Справка</p>
            <h2 className="modal__title" id="system-dialog-title">
              О системе и границах данных
            </h2>
          </div>
          <button type="button" className="iconbtn" onClick={onClose} aria-label="Закрыть справку" title="Закрыть">
            <X size={17} aria-hidden="true" />
          </button>
        </div>

        <div className="modal__body">
          {!system && !systemError && (
            <p className="hint" role="status">
              <LoaderCircle size={15} className="spin" aria-hidden="true" /> Загружаем состояние системы…
            </p>
          )}
          {!system && systemError && (
            <p className="form-error" role="alert">
              {systemError}{' '}
              <button type="button" className="link-btn" onClick={() => void refreshSystem()}>
                Повторить
              </button>
            </p>
          )}

          {system && (
            <>
              {coverage && (
                <section className="modal__section">
                  <h3 className="modal__section-title">
                    <Database size={15} aria-hidden="true" /> Что показывает атлас
                  </h3>
                  <blockquote className="modal__coverage">{coverage}</blockquote>
                  <p className="fine-print">
                    Атлас не является зеркалом интернета и не заменяет поисковые системы: это карта
                    того, что вы сознательно сохранили и проверили.
                  </p>
                </section>
              )}

              <section className="modal__section">
                <h3 className="modal__section-title">Версия и среда</h3>
                <dl className="fact-list">
                  <Fact label="Сборка">
                    {system.app_name} <span className="mono">{system.version}</span>{' '}
                    <Badge tone="accent">MVP</Badge>
                  </Fact>
                  <Fact label="Среда">{system.environment}</Fact>
                  <Fact label="База данных">
                    {system.database === 'postgresql'
                      ? 'PostgreSQL'
                      : 'SQLite (локальный файл, режим без настройки)'}
                  </Fact>
                </dl>
              </section>

              {system.health && (
                <section className="modal__section" aria-labelledby="system-health-title">
                  <h3 className="modal__section-title" id="system-health-title">
                    <Activity size={15} aria-hidden="true" /> Состояние и наблюдаемость
                  </h3>
                  <p className="health-summary">
                    Общее состояние:{' '}
                    <Badge tone={healthTone(system.health.status)}>
                      {healthLabel(system.health.status)}
                    </Badge>{' '}
                    · активных обходов: {system.health.active_jobs} · расписаний к запуску:{' '}
                    {system.health.due_schedules}
                  </p>
                  <dl className="fact-list">
                    {Object.entries(system.health.components)
                      .filter(([, component]) => component && typeof component === 'object')
                      .map(([key, component]) => (
                        <Fact key={key} label={COMPONENT_LABELS[key] ?? key}>
                          <Badge tone={healthTone(component.status)}>
                            {healthLabel(component.status)}
                          </Badge>
                          {componentDetail(key, component as unknown as Record<string, unknown>) && (
                            <span className="health-detail">
                              {' '}
                              · {componentDetail(key, component as unknown as Record<string, unknown>)}
                            </span>
                          )}
                        </Fact>
                      ))}
                    {system.worker?.last_heartbeat_at && (
                      <Fact label="Heartbeat воркера">
                        <span title={formatDateTime(String(system.worker.last_heartbeat_at))}>
                          {relativeTime(String(system.worker.last_heartbeat_at))}
                        </span>
                      </Fact>
                    )}
                  </dl>
                  {system.metrics && (
                    <>
                      <p className="fine-print">
                        Метрики текущего процесса (сбрасываются при перезапуске; устойчивое
                        состояние задач хранится в БД). Средняя длительность обхода:{' '}
                        <b>{system.metrics.crawl_duration_ms_avg} мс</b>.
                      </p>
                      <dl className="metrics-grid">
                        {METRIC_LABELS.map(([key, label]) => (
                          <div key={key} className="metrics-grid__cell">
                            <dt>{label}</dt>
                            <dd>{system.metrics?.counters[key] ?? 0}</dd>
                          </div>
                        ))}
                      </dl>
                    </>
                  )}
                </section>
              )}

              <section className="modal__section">
                <h3 className="modal__section-title">Обход публичных сайтов</h3>
                <dl className="fact-list">
                  <Fact label="Режим">
                    {system.crawler.mode === 'redis'
                      ? 'очередь Redis + отдельный воркер'
                      : 'встроенный фоновый обработчик (inline)'}
                  </Fact>
                  <Fact label="Очередь">
                    {system.crawler.queue === 'redis'
                      ? `Redis подключён · задач в очереди: ${system.crawler.redis.queue_length}`
                      : system.crawler.redis.enabled
                        ? system.crawler.redis.connected
                          ? 'встроенная (Redis подключён как кэш)'
                          : 'встроенная · Redis недоступен'
                        : 'встроенная · Redis отключён'}
                  </Fact>
                  <Fact label="User-Agent">
                    <span className="mono">{system.crawler.user_agent}</span>
                  </Fact>
                  <Fact label="robots.txt">
                    соблюдается; при недоступности или ошибке 401/403/5xx страница не обходится
                  </Fact>
                  <Fact label="Ограничения на запуск">
                    глубина ≤ {system.limits.max_depth} · страниц ≤ {system.limits.max_pages} · на домен ≤{' '}
                    {system.limits.max_pages_per_domain} · задержка {system.limits.min_request_delay_ms}–
                    {system.limits.max_request_delay_ms} мс · редиректов ≤ {system.limits.max_redirects} ·
                    ответ ≤ {Math.round(system.limits.max_response_bytes / 1024)} КБ
                  </Fact>
                  <Fact label="Параллельность">
                    до {system.crawler.global_concurrency} запросов одновременно
                  </Fact>
                  <Fact label="Заблокировано">
                    {system.crawler.blocked_targets.join(' · ')}
                  </Fact>
                </dl>
              </section>

              <section className="modal__section">
                <h3 className="modal__section-title">Необязательные интеграции</h3>
                <dl className="fact-list">
                  <Fact label="AI-анализ">
                    {system.ai.configured ? (
                      <>
                        включён · <span className="mono">{system.ai.model}</span> ({system.ai.provider})
                      </>
                    ) : (
                      <>
                        выключен · ключ <span className="mono">{system.ai.api_key_env}</span> и модель{' '}
                        <span className="mono">AI_MODEL</span> не заданы
                      </>
                    )}
                  </Fact>
                  <Fact label="Веб-поиск">
                    {system.search.configured ? (
                      <>
                        включён · провайдер <span className="mono">{system.search.provider}</span>
                      </>
                    ) : (
                      <>
                        выключен · ключ <span className="mono">{system.search.api_key_env}</span> не задан
                      </>
                    )}
                  </Fact>
                </dl>
                <p className="fine-print">
                  {system.ai.configured
                    ? system.ai.notice
                    : 'Обе интеграции необязательны: без них поиск по сохранённому графу, обход, заметки и экспорт работают полностью.'}
                </p>
              </section>

              <section className="modal__section">
                <h3 className="modal__section-title">Демо-набор</h3>
                <p className="fine-print">
                  <span className="mono">{system.demo_workspace_id}</span> — {system.demo_disclaimer} Он
                  не показывается в глобальном атласе и доступен только для чтения.
                </p>
              </section>

              <div className="modal__foot">
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => void refreshSystem()}
                >
                  <RefreshCw size={14} aria-hidden="true" /> Обновить состояние
                </button>
                <span className="fine-print">
                  Секреты и ключи API в интерфейс не передаются.
                </span>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
