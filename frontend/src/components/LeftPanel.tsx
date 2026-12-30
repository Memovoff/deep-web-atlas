import { Compass, GitCompareArrows, Layers, ListChecks, PanelLeftClose, StickyNote } from 'lucide-react';
import { useAtlas, type LeftTab } from '../state/AtlasContext';
import { ResearchTab } from './left/ResearchTab';
import { LayersTab } from './left/LayersTab';
import { ReviewTab } from './left/ReviewTab';
import { CompareTab } from './left/CompareTab';
import { JournalTab } from './left/JournalTab';

const TABS: { id: LeftTab; label: string; icon: typeof Compass }[] = [
  { id: 'research', label: 'Исследования', icon: Compass },
  { id: 'layers', label: 'Слои', icon: Layers },
  { id: 'review', label: 'Проверка', icon: ListChecks },
  { id: 'compare', label: 'Сравнение', icon: GitCompareArrows },
  { id: 'journal', label: 'Журнал', icon: StickyNote },
];

export function LeftPanel() {
  const { leftTab, setLeftTab, closeLeft } = useAtlas();

  const onTabKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const index = TABS.findIndex((tab) => tab.id === leftTab);
    const delta = event.key === 'ArrowRight' ? 1 : -1;
    const next = TABS[(index + delta + TABS.length) % TABS.length];
    setLeftTab(next.id);
    const target = document.getElementById(`left-tab-${next.id}`);
    target?.focus();
  };

  return (
    <aside id="left-panel" className="panel panel--left" aria-label="Журнал исследования">
      <header className="panel__head">
        <div>
          <p className="eyebrow">Полевой журнал</p>
          <h2 className="panel__title">Журнал исследователя</h2>
        </div>
        <button
          type="button"
          className="iconbtn"
          onClick={closeLeft}
          aria-label="Свернуть журнал"
          title="Свернуть журнал"
        >
          <PanelLeftClose size={17} aria-hidden="true" />
        </button>
      </header>

      <div className="tabs" role="tablist" aria-label="Разделы журнала" onKeyDown={onTabKeyDown}>
        {TABS.map((tab) => {
          const Icon = tab.icon;
          const active = leftTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`left-tab-${tab.id}`}
              className={`tab ${active ? 'is-active' : ''}`}
              aria-selected={active}
              aria-controls="left-panel-content"
              tabIndex={active ? 0 : -1}
              onClick={() => setLeftTab(tab.id)}
            >
              <Icon size={15} aria-hidden="true" />
              {tab.label}
            </button>
          );
        })}
      </div>

      <div
        className="panel__body"
        role="tabpanel"
        id="left-panel-content"
        aria-labelledby={`left-tab-${leftTab}`}
        tabIndex={0}
      >
        {leftTab === 'research' && <ResearchTab />}
        {leftTab === 'layers' && <LayersTab />}
        {leftTab === 'review' && <ReviewTab />}
        {leftTab === 'compare' && <CompareTab />}
        {leftTab === 'journal' && <JournalTab />}
      </div>
    </aside>
  );
}
