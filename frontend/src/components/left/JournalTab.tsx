import { useState, type FormEvent } from 'react';
import { LoaderCircle, Plus, StickyNote, X } from 'lucide-react';
import { useAtlas } from '../../state/AtlasContext';
import { formatDateTime, shortTitle } from '../../lib/format';
import { ConfirmButton } from '../ConfirmButton';

/** Journal tab: workspace-level notes and collections (per research). */
export function JournalTab() {
  const {
    mode,
    workspace,
    workspaceId,
    notes,
    collections,
    addNote,
    deleteNote,
    addCollection,
    deleteCollection,
    removeFromCollection,
    selectNode,
    openLeftTab,
  } = useAtlas();

  const [noteBody, setNoteBody] = useState('');
  const [noteBusy, setNoteBusy] = useState(false);
  const [noteError, setNoteError] = useState<string | null>(null);
  const [collectionName, setCollectionName] = useState('');
  const [collectionBusy, setCollectionBusy] = useState(false);
  const [collectionError, setCollectionError] = useState<string | null>(null);

  if (mode !== 'local' || !workspaceId) {
    return (
      <div className="stack">
        <section className="panel-section">
          <div className="section-head">
            <h3 className="section-title">Журнал исследования</h3>
          </div>
          <p className="hint">
            Заметки и коллекции принадлежат конкретному исследованию. Сейчас открыт глобальный
            атлас — выберите исследование в списке или создайте новое.
          </p>
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => openLeftTab('research')}
          >
            К списку исследований
          </button>
        </section>
      </div>
    );
  }

  const canEdit = Boolean(workspace && !workspace.is_demo);

  const submitNote = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = noteBody.trim();
    if (!body || noteBusy) return;
    setNoteBusy(true);
    setNoteError(null);
    try {
      await addNote(body);
      setNoteBody('');
    } catch (error) {
      setNoteError(error instanceof Error ? error.message : 'Не удалось сохранить заметку');
    } finally {
      setNoteBusy(false);
    }
  };

  const submitCollection = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const name = collectionName.trim();
    if (!name || collectionBusy) return;
    setCollectionBusy(true);
    setCollectionError(null);
    try {
      await addCollection(name);
      setCollectionName('');
    } catch (error) {
      setCollectionError(error instanceof Error ? error.message : 'Не удалось создать коллекцию');
    } finally {
      setCollectionBusy(false);
    }
  };

  return (
    <div className="stack">
      {!canEdit && (
        <p className="notice notice--demo">
          Демо-набор доступен только для чтения: заметки и коллекции здесь не изменяются. Создайте
          своё исследование, чтобы вести журнал.
        </p>
      )}

      <section className="panel-section" aria-labelledby="notes-title">
        <div className="section-head">
          <h3 className="section-title" id="notes-title">
            Заметки
          </h3>
          <span className="section-note">{notes.length}</span>
        </div>

        {canEdit && (
          <form className="stack stack--sm" onSubmit={submitNote}>
            <div className="field">
              <label htmlFor="journal-note-body">Новая запись</label>
              <textarea
                id="journal-note-body"
                className="input textarea"
                rows={3}
                placeholder="Наблюдение, вопрос, версия для проверки…"
                value={noteBody}
                onChange={(event) => setNoteBody(event.target.value)}
                maxLength={8000}
                disabled={noteBusy}
              />
            </div>
            {noteError && (
              <p className="form-error" role="alert">
                {noteError}
              </p>
            )}
            <button
              type="submit"
              className="btn btn--primary btn--block"
              disabled={noteBusy || !noteBody.trim()}
            >
              {noteBusy ? (
                <LoaderCircle size={15} className="spin" aria-hidden="true" />
              ) : (
                <StickyNote size={15} aria-hidden="true" />
              )}
              Записать в журнал
            </button>
          </form>
        )}

        {notes.length === 0 ? (
          <p className="hint">
            Заметок пока нет. Записи можно привязывать к объектам из досье — тогда они появятся и
            здесь, и в карточке объекта.
          </p>
        ) : (
          <ul className="note-list">
            {notes.map((note) => (
              <li key={note.id} className="note-entry">
                <p className="note-entry__body">{note.body}</p>
                <div className="note-entry__meta">
                  <span title={formatDateTime(note.updated_at)}>
                    {formatDateTime(note.updated_at)}
                  </span>
                  {note.node_id && note.node_title && (
                    <button
                      type="button"
                      className="link-btn"
                      onClick={() => selectNode(note.node_id!)}
                      title={note.node_url ?? undefined}
                    >
                      → {shortTitle(note.node_title, 28)}
                    </button>
                  )}
                  {canEdit && (
                    <ConfirmButton
                      title="Удалить заметку"
                      className="iconbtn iconbtn--xs iconbtn--danger note-entry__delete"
                      iconSize={12}
                      onConfirm={() => deleteNote(note.id)}
                    />
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel-section" aria-labelledby="collections-title">
        <div className="section-head">
          <h3 className="section-title" id="collections-title">
            Коллекции
          </h3>
          <span className="section-note">{collections.length}</span>
        </div>

        {canEdit && (
          <form className="inline-form" onSubmit={submitCollection}>
            <label className="sr-only" htmlFor="new-collection-name">
              Название коллекции
            </label>
            <input
              id="new-collection-name"
              className="input"
              type="text"
              placeholder="Название коллекции"
              value={collectionName}
              onChange={(event) => setCollectionName(event.target.value)}
              maxLength={200}
              disabled={collectionBusy}
            />
            <button
              type="submit"
              className="btn btn--sm"
              disabled={collectionBusy || !collectionName.trim()}
            >
              {collectionBusy ? (
                <LoaderCircle size={14} className="spin" aria-hidden="true" />
              ) : (
                <Plus size={14} aria-hidden="true" />
              )}
              Создать
            </button>
          </form>
        )}
        {collectionError && (
          <p className="form-error" role="alert">
            {collectionError}
          </p>
        )}

        {collections.length === 0 ? (
          <p className="hint">Коллекций пока нет.</p>
        ) : (
          <ul className="collection-list">
            {collections.map((collection) => (
              <li key={collection.id} className="collection">
                <div className="collection__head">
                  <span className="collection__name">
                    {collection.name}
                    {collection.is_default && (
                      <span className="collection__default">по умолчанию</span>
                    )}
                  </span>
                  <span className="collection__count" title="Объектов в коллекции">
                    {collection.items.length}
                  </span>
                  {canEdit && !collection.is_default && (
                    <ConfirmButton
                      title={`Удалить коллекцию «${collection.name}»`}
                      className="iconbtn iconbtn--xs iconbtn--danger"
                      iconSize={12}
                      onConfirm={() => deleteCollection(collection.id)}
                    />
                  )}
                </div>
                {collection.items.length === 0 ? (
                  <p className="hint">
                    Пока пусто — добавляйте объекты из досье выбранного узла.
                  </p>
                ) : (
                  <ul className="collection__items">
                    {collection.items.map((item) => (
                      <li key={item.node_id} className="collection__item">
                        <button
                          type="button"
                          className="link-btn collection__link"
                          onClick={() => selectNode(item.node_id)}
                          title={item.url ?? undefined}
                        >
                          {shortTitle(item.title, 36)}
                        </button>
                        {canEdit && (
                          <button
                            type="button"
                            className="iconbtn iconbtn--xs"
                            onClick={() => void removeFromCollection(collection.id, item.node_id)}
                            aria-label={`Убрать «${item.title}» из коллекции «${collection.name}»`}
                            title="Убрать из коллекции"
                          >
                            <X size={12} aria-hidden="true" />
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
