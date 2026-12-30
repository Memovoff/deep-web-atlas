import { useEffect, useRef } from 'react';
import { Database, LoaderCircle, RefreshCw, X } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { Badge } from './ui';

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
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
        <header className="modal__head">
          <div>
            <p className="eyebrow">Справка</p>
            <h2 className="modal__title" id="system-dialog-title">
              О системе и границах данных
            </h2>
          </div>
          <button type="button" className="iconbtn" onClick={onClose} aria-label="Закрыть справку" title="Закрыть">
            <X size={17} aria-hidden="true" />
          </button>
        </header>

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
