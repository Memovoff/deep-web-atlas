import { useState, type FormEvent } from 'react';
import { FileJson, FileText, LoaderCircle, Plus } from 'lucide-react';
import { api } from '../../api/client';
import { useAtlas } from '../../state/AtlasContext';
import { formatDateTime, shortUrl } from '../../lib/format';
import { jobStatusLabel } from '../../lib/labels';
import { Badge } from '../ui';
import { ConfirmButton } from '../ConfirmButton';
import { CrawlCard } from './CrawlCard';
import { ScheduleCard } from './ScheduleCard';

const ACTIVE_JOB = new Set(['queued', 'running', 'paused']);

/** Research tab: active research summary, crawl form, index of all researches, creation form. */
export function ResearchTab() {
  const {
    mode,
    workspaceId,
    workspace,
    workspaces,
    workspacesLoading,
    systemError,
    refreshSystem,
    openWorkspace,
    createWorkspace,
    deleteWorkspace,
    canWrite,
    canDeleteWorkspace,
    workspaceRole,
  } = useAtlas();

  const [title, setTitle] = useState('');
  const [query, setQuery] = useState('');
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (creating) return;
    if (!title.trim()) {
      setFormError('Дайте исследованию название — оно появится в журнале и на листе карты.');
      const input = document.getElementById('new-workspace-title');
      if (input instanceof HTMLInputElement) input.focus();
      return;
    }
    setCreating(true);
    setFormError(null);
    try {
      await createWorkspace({ title: title.trim(), query: query.trim() || undefined });
      setTitle('');
      setQuery('');
    } catch (error) {
      setFormError(error instanceof Error ? error.message : 'Не удалось создать исследование');
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="stack">
      {mode === 'local' && workspace && (
        <section className="panel-section current-research" aria-labelledby="current-research-title">
          <div className="section-head">
            <h3 className="section-title" id="current-research-title">
              Текущее исследование
            </h3>
            {workspace.is_demo ? (
              <Badge tone="demo">демо · только чтение</Badge>
            ) : (
              <Badge tone="confirmed">рабочая область</Badge>
            )}
          </div>

          <p className="current-research__title">{workspace.title}</p>
          {workspace.query && <p className="current-research__query">«{workspace.query}»</p>}
          {workspace.description && <p className="current-research__desc">{workspace.description}</p>}

          <dl className="stat-row">
            <div>
              <dt>объектов</dt>
              <dd>{workspace.stats.nodes}</dd>
            </div>
            <div>
              <dt>связей</dt>
              <dd>{workspace.stats.edges}</dd>
            </div>
            <div>
              <dt>источников</dt>
              <dd>{workspace.stats.sources}</dd>
            </div>
            <div>
              <dt>заметок</dt>
              <dd>{workspace.stats.notes}</dd>
            </div>
          </dl>

          <p className="current-research__seed">
            <span className="eyebrow">старт</span>{' '}
            <span className="mono" title={workspace.seed_url ?? undefined}>
              {workspace.seed_url ? shortUrl(workspace.seed_url, 44) : 'обход ещё не запускался'}
            </span>
          </p>

          <div className="btn-row">
            <a
              className="btn btn--sm"
              href={api.exportUrl(workspace.id, 'json')}
              download
              title="Скачать исследование в JSON (узлы, связи, источники, доказательства)"
            >
              <FileJson size={14} aria-hidden="true" /> JSON
            </a>
            <a
              className="btn btn--sm"
              href={api.exportUrl(workspace.id, 'markdown')}
              download
              title="Скачать исследование в Markdown"
            >
              <FileText size={14} aria-hidden="true" /> Markdown
            </a>
            {!workspace.is_demo && canDeleteWorkspace && (
              <ConfirmButton
                title="Удалить исследование"
                confirmLabel="Удалить?"
                className="iconbtn iconbtn--sm iconbtn--danger current-research__delete"
                onConfirm={() => deleteWorkspace(workspace.id)}
              />
            )}
          </div>

          {workspace.is_demo && (
            <p className="notice notice--demo">
              Демо-набор синтетический: домены <span className="mono">.example</span>, все совпадения
              случайны. Он доступен только для чтения и не входит в глобальный атлас. Создайте своё
              исследование, чтобы обходить сайты, добавлять связи и заметки.
            </p>
          )}
        </section>
      )}

      {mode === 'local' && workspace && !workspace.is_demo && canWrite && (
        <>
          <CrawlCard />
          <ScheduleCard />
        </>
      )}
      {mode === 'local' && workspace && !workspace.is_demo && !canWrite && (
        <p className="notice" role="status">
          Ваша роль в этом исследовании — наблюдатель. Данные доступны для чтения и экспорта;
          изменения и обходы отключены.
        </p>
      )}
      {mode === 'local' && workspaceRole && (
        <p className="hint" data-testid="workspace-role">
          Ваша роль: {workspaceRole === 'owner' ? 'владелец' : workspaceRole === 'admin' ? 'администратор' : workspaceRole === 'member' ? 'участник' : 'наблюдатель'}.
        </p>
      )}

      <section className="panel-section" aria-labelledby="researches-title">
        <div className="section-head">
          <h3 className="section-title" id="researches-title">
            Исследования
          </h3>
          <span className="section-note">{workspaces.length || '—'}</span>
        </div>

        {mode === 'global' && (
          <p className="hint">
            Глобальный атлас объединяет все ваши исследования и не показывает демо-набор. Откройте
            исследование, чтобы запустить обход, вести заметки и коллекции.
          </p>
        )}

        {workspacesLoading && !workspaces.length && (
          <div className="index-list" aria-hidden="true">
            <span className="skeleton-line" />
            <span className="skeleton-line" />
            <span className="skeleton-line skeleton-line--short" />
          </div>
        )}

        {!workspacesLoading && !workspaces.length && (
          <p className="hint">Исследований пока нет. Создайте первое в форме ниже.</p>
        )}

        <ol className="index-list">
          {workspaces.map((item, index) => {
            const active = mode === 'local' && workspaceId === item.id;
            const jobActive = item.last_job && ACTIVE_JOB.has(item.last_job.status);
            return (
              <li key={item.id} className={`index-row ${active ? 'is-active' : ''}`}>
                <button
                  type="button"
                  className="index-row__main"
                  onClick={() => openWorkspace(item.id)}
                  aria-current={active ? 'page' : undefined}
                  title={`Открыть исследование · изменено ${formatDateTime(item.updated_at)}`}
                >
                  <span className="index-row__num" aria-hidden="true">
                    {String(index + 1).padStart(2, '0')}
                  </span>
                  <span className="index-row__body">
                    <span className="index-row__title-line">
                      <span className="index-row__title">{item.title}</span>
                      {item.is_demo && <Badge tone="demo">демо</Badge>}
                      <span className="index-row__leader" aria-hidden="true" />
                      <span
                        className="index-row__count"
                        aria-label={`${item.stats.nodes} объектов, ${item.stats.edges} связей`}
                      >
                        {item.stats.nodes} / {item.stats.edges}
                      </span>
                    </span>
                    <span className="index-row__meta">
                      {item.is_demo
                        ? 'синтетический набор · только чтение'
                        : item.seed_url
                          ? `старт: ${shortUrl(item.seed_url, 30)}`
                          : 'обход ещё не запускался'}
                      {jobActive && item.last_job
                        ? ` · ${jobStatusLabel(item.last_job.status).toLowerCase()}`
                        : ''}
                    </span>
                  </span>
                </button>
                {!item.is_demo && item.role === 'owner' && (
                  <div className="index-row__actions">
                    <ConfirmButton
                      title={`Удалить исследование «${item.title}»`}
                      onConfirm={() => deleteWorkspace(item.id)}
                    />
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      </section>

      <section className="panel-section" aria-labelledby="new-research-title">
        <div className="section-head">
          <h3 className="section-title" id="new-research-title">
            Новое исследование
          </h3>
        </div>
        <form className="stack stack--sm" onSubmit={submit} noValidate>
          <div className="field">
            <label htmlFor="new-workspace-title">Название</label>
            <input
              id="new-workspace-title"
              className="input"
              type="text"
              placeholder="Например: Открытые данные о климате"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              maxLength={300}
              autoComplete="off"
              disabled={creating}
            />
          </div>
          <div className="field">
            <label htmlFor="new-workspace-query">
              Исследовательский вопрос <span className="label-optional">необязательно</span>
            </label>
            <input
              id="new-workspace-query"
              className="input"
              type="text"
              placeholder="Что вы ищете?"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              maxLength={500}
              autoComplete="off"
              disabled={creating}
            />
          </div>
          {formError && (
            <p className="form-error" role="alert">
              {formError}
            </p>
          )}
          <button type="submit" className="btn btn--primary btn--block" disabled={creating}>
            {creating ? (
              <LoaderCircle size={15} className="spin" aria-hidden="true" />
            ) : (
              <Plus size={15} aria-hidden="true" />
            )}
            {creating ? 'Создаём…' : 'Создать исследование'}
          </button>
          <p className="hint">
            У каждого исследования свой граф, заметки, коллекции и обходы. Узлы общие для всего
            атласа, а связи и доказательства принадлежат рабочей области.
          </p>
        </form>
      </section>

      {systemError && (
        <p className="notice notice--warn" role="status">
          Не удалось получить состояние системы: {systemError}.{' '}
          <button type="button" className="link-btn" onClick={() => void refreshSystem()}>
            Повторить
          </button>
        </p>
      )}
    </div>
  );
}
