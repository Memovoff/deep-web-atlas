import { useCallback, useEffect, useRef, useState } from 'react';
import {
  CornerDownLeft,
  ExternalLink,
  LoaderCircle,
  Search,
  X,
} from 'lucide-react';
import { api } from '../api/client';
import type { SearchResult, WebSearchResponse } from '../api/types';
import { useAtlas } from '../state/AtlasContext';
import { nodeTypeLabel } from '../lib/labels';
import { shortTitle, shortUrl } from '../lib/format';
import { TypeIcon } from './ui';

/**
 * Top-bar search. Suggestions come from the saved atlas graph (/api/search).
 * Enter applies the query as a sheet filter; clicking a suggestion jumps to the
 * node. Optional external web search results are only hints and never enter the
 * graph until a crawl is started from them.
 */
export function SearchBox() {
  const {
    mode,
    workspaceId,
    workspace,
    filters,
    setGraphQuery,
    selectNode,
    system,
    notify,
    prefillCrawl,
  } = useAtlas();

  const [value, setValue] = useState('');
  const [open, setOpen] = useState(false);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchedQuery, setSearchedQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(-1);
  const [webLoading, setWebLoading] = useState(false);
  const [webData, setWebData] = useState<WebSearchResponse | null>(null);
  const [webError, setWebError] = useState<string | null>(null);

  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const seqRef = useRef(0);
  const lastAppliedRef = useRef<string | null>(null);

  const query = value.trim();
  const canCrawl = mode === 'local' && Boolean(workspace) && !workspace!.is_demo;
  const showDropdown = open && query.length >= 2;
  const freshResults = searchedQuery === query ? results : [];

  // If the sheet filter was cleared elsewhere (reset filters / plate chip), sync the input.
  useEffect(() => {
    if (!filters.q && lastAppliedRef.current) {
      lastAppliedRef.current = null;
      setValue('');
    }
  }, [filters.q]);

  // Close and clear on scope change.
  const scopeKey = `${mode}:${workspaceId ?? ''}`;
  const previousScope = useRef(scopeKey);
  useEffect(() => {
    if (previousScope.current === scopeKey) return;
    previousScope.current = scopeKey;
    seqRef.current += 1;
    lastAppliedRef.current = null;
    setValue('');
    setResults([]);
    setSearchedQuery('');
    setSearching(false);
    setActiveIndex(-1);
    setOpen(false);
    setWebLoading(false);
    setWebData(null);
    setWebError(null);
  }, [scopeKey]);

  // Atlas suggestions (debounced) for the typed text.
  useEffect(() => {
    setWebData(null);
    setWebError(null);
    setActiveIndex(-1);
    const q = value.trim();
    if (q.length < 2) {
      seqRef.current += 1;
      setResults([]);
      setSearchedQuery('');
      setSearching(false);
      return undefined;
    }
    const seq = ++seqRef.current;
    setSearching(true);
    const timer = window.setTimeout(() => {
      api
        .search({ q, mode, workspaceId: mode === 'local' ? workspaceId : null })
        .then((response) => {
          if (seq !== seqRef.current) return;
          setResults(response.results);
          setSearchedQuery(q);
        })
        .catch(() => {
          if (seq !== seqRef.current) return;
          setResults([]);
          setSearchedQuery(q);
        })
        .finally(() => {
          if (seq === seqRef.current) setSearching(false);
        });
    }, 260);
    return () => window.clearTimeout(timer);
  }, [value, mode, workspaceId]);

  // "/" focuses search from anywhere outside a text field.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (!target) return;
      const tag = target.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      event.preventDefault();
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // Close on outside pointer down.
  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  const cancelWeb = () => {
    setWebData(null);
    setWebError(null);
  };

  const clearAll = useCallback(() => {
    lastAppliedRef.current = null;
    cancelWeb();
    setValue('');
    setResults([]);
    setSearchedQuery('');
    setActiveIndex(-1);
    setOpen(false);
    if (filters.q) setGraphQuery('');
  }, [filters.q, setGraphQuery]);

  const chooseNode = (node: SearchResult) => {
    lastAppliedRef.current = null;
    setValue('');
    setResults([]);
    setSearchedQuery('');
    setActiveIndex(-1);
    setOpen(false);
    cancelWeb();
    if (filters.q) setGraphQuery('');
    selectNode(node.id);
    inputRef.current?.blur();
  };

  const applyFilter = () => {
    if (!query) return;
    lastAppliedRef.current = query;
    setGraphQuery(query);
    setOpen(false);
    setActiveIndex(-1);
    inputRef.current?.blur();
  };

  const runWebSearch = async () => {
    if (!query) return;
    setWebLoading(true);
    setWebError(null);
    try {
      const response = await api.searchWeb(query);
      setWebData(response);
    } catch (error) {
      setWebData(null);
      setWebError(error instanceof Error ? error.message : 'Веб-поиск недоступен');
    } finally {
      setWebLoading(false);
    }
  };

  const takeForCrawl = (url: string) => {
    prefillCrawl(url);
    setOpen(false);
    inputRef.current?.blur();
    notify('URL подставлен в форму обхода. Проверьте лимиты и запустите обход.', 'info');
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' && showDropdown) {
      event.preventDefault();
      if (freshResults.length) {
        setActiveIndex((index) => (index + 1) % freshResults.length);
      }
      return;
    }
    if (event.key === 'ArrowUp' && showDropdown) {
      event.preventDefault();
      if (freshResults.length) {
        setActiveIndex((index) => (index <= 0 ? freshResults.length - 1 : index - 1));
      }
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      if (showDropdown && activeIndex >= 0 && freshResults[activeIndex]) {
        chooseNode(freshResults[activeIndex]);
      } else {
        applyFilter();
      }
      return;
    }
    if (event.key === 'Escape') {
      if (showDropdown) {
        event.stopPropagation();
        setOpen(false);
        setActiveIndex(-1);
      } else if (value) {
        clearAll();
      } else {
        inputRef.current?.blur();
      }
    }
  };

  const searchConfigured = Boolean(system?.search.configured);
  const webResults = webData?.results ?? [];
  const showWebData = webData && webData.configured;

  return (
    <div
      className="search"
      ref={rootRef}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setOpen(false);
        }
      }}
    >
      <div className={`search__field ${showDropdown ? 'is-open' : ''}`}>
        <Search size={16} className="search__icon" aria-hidden="true" />
        <input
          ref={inputRef}
          id="atlas-search"
          className="search__input"
          type="text"
          role="combobox"
          aria-expanded={showDropdown}
          aria-controls="atlas-search-listbox"
          aria-autocomplete="list"
          aria-label="Поиск по атласу"
          aria-activedescendant={activeIndex >= 0 ? `search-option-${activeIndex}` : undefined}
          autoComplete="off"
          spellCheck={false}
          placeholder="Найти объект, домен, тему…"
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={handleKeyDown}
        />
        {value ? (
          <button
            type="button"
            className="search__clear"
            onClick={clearAll}
            aria-label="Очистить поиск и фильтр"
            title="Очистить"
          >
            <X size={14} aria-hidden="true" />
          </button>
        ) : (
          <kbd className="search__kbd" aria-hidden="true" title="Нажмите /, чтобы перейти к поиску">
            /
          </kbd>
        )}
      </div>

      {showDropdown && (
        <div className="search__pop" id="atlas-search-listbox">
          <div className="search__section-head">
            <span className="eyebrow">Сохранённый атлас</span>
            <span className="search__hint">Enter — фильтр листа</span>
          </div>

          {searching && !freshResults.length && (
            <p className="search__status" role="status">
              <LoaderCircle size={14} className="spin" aria-hidden="true" /> Ищем в атласе…
            </p>
          )}

          {!searching && searchedQuery === query && !freshResults.length && (
            <p className="search__status search__status--empty">
              В атласе ничего не найдено по запросу «{query}». Enter применит его как фильтр листа.
            </p>
          )}

          {freshResults.length > 0 && (
            <ul className="search__list" role="listbox" aria-label="Найденные объекты">
              {freshResults.map((node, index) => (
                <li key={node.id} role="presentation">
                  <button
                    type="button"
                    id={`search-option-${index}`}
                    role="option"
                    aria-selected={index === activeIndex}
                    className={`search-option ${index === activeIndex ? 'is-active' : ''}`}
                    onMouseEnter={() => setActiveIndex(index)}
                    onClick={() => chooseNode(node)}
                  >
                    <span className={`search-option__icon node-dot--${node.type.toLowerCase()}`}>
                      <TypeIcon type={node.type} size={15} />
                    </span>
                    <span className="search-option__main">
                      <span className="search-option__title">{shortTitle(node.title, 58)}</span>
                      <span className="search-option__meta">
                        {nodeTypeLabel(node.type)}
                        {node.url ? ` · ${shortUrl(node.url, 44)}` : ''}
                      </span>
                    </span>
                    <CornerDownLeft size={14} className="search-option__go" aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}

          {freshResults.length > 3 && (
            <p className="search__more">
              Показаны первые {freshResults.length} совпадений. Уточните запрос или нажмите Enter, чтобы
              отфильтровать карту.
            </p>
          )}

          <div className="search__web">
            <div className="search__section-head">
              <span className="eyebrow">Внешний веб-поиск</span>
              {searchConfigured ? (
                <span className="search__hint">подсказки, не источники</span>
              ) : (
                <span className="search__hint">необязательно</span>
              )}
            </div>
            {!searchConfigured ? (
              <p className="search__status search__status--muted">
                Веб-поиск не настроен — ищем только по сохранённому атласу. Чтобы добавить новый сайт,
                вставьте его URL в форму обхода.
              </p>
            ) : (
              <>
                {!webData && !webLoading && !webError && (
                  <button type="button" className="btn btn--sm search__web-btn" onClick={runWebSearch}>
                    <Search size={14} aria-hidden="true" />
                    Найти в вебе: «{shortTitle(query, 34)}»
                  </button>
                )}
                {webLoading && (
                  <p className="search__status" role="status">
                    <LoaderCircle size={14} className="spin" aria-hidden="true" /> Спрашиваем{' '}
                    {system?.search.provider ?? 'веб-поиск'}…
                  </p>
                )}
                {webError && (
                  <p className="search__status search__status--error" role="alert">
                    {webError}{' '}
                    <button type="button" className="link-btn" onClick={runWebSearch}>
                      Повторить
                    </button>
                  </p>
                )}
                {webData && !webData.configured && (
                  <p className="search__status search__status--muted">{webData.notice}</p>
                )}
                {showWebData && !webResults.length && (
                  <p className="search__status search__status--empty">Веб-поиск не дал результатов.</p>
                )}
                {showWebData && webResults.length > 0 && (
                  <>
                    <ul className="web-results">
                      {webResults.map((item) => (
                        <li key={item.url} className="web-result">
                          <div className="web-result__main">
                            <a
                              className="web-result__title"
                              href={item.url}
                              target="_blank"
                              rel="noreferrer noopener"
                            >
                              {item.title || item.url}
                              <ExternalLink size={12} aria-hidden="true" />
                            </a>
                            <span className="web-result__url">{shortUrl(item.url, 52)}</span>
                            {item.description && (
                              <span className="web-result__desc">{shortTitle(item.description, 120)}</span>
                            )}
                          </div>
                          {canCrawl && (
                            <button
                              type="button"
                              className="btn btn--sm web-result__take"
                              onClick={() => takeForCrawl(item.url)}
                              title="Подставить URL в форму обхода"
                            >
                              В обход
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                    <p className="search__more">{webData.notice}</p>
                    {!canCrawl && (
                      <p className="search__more">
                        Обход доступен в собственном локальном исследовании: откройте его в журнале
                        или создайте новое.
                      </p>
                    )}
                  </>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
