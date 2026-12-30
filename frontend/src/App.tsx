import { useEffect } from 'react';
import { PanelLeftOpen, PanelRightOpen } from 'lucide-react';
import { useAtlas } from './state/AtlasContext';
import { TopBar } from './components/TopBar';
import { LeftPanel } from './components/LeftPanel';
import { MapPlate } from './components/MapPlate';
import { RightPanel } from './components/RightPanel';
import { BottomBar } from './components/BottomBar';
import { Toasts } from './components/Toasts';

export default function App() {
  const { leftOpen, rightOpen, toggleLeft, toggleRight, closeLeft, closeRight } = useAtlas();

  // On narrow screens panels are drawers: Escape closes them, and only one stays open.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) {
          return;
        }
      }
      if (window.innerWidth >= 1240) return;
      if (leftOpen || rightOpen) {
        closeLeft();
        closeRight();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [leftOpen, rightOpen, closeLeft, closeRight]);

  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth < 1240 && leftOpen && rightOpen) closeLeft();
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [leftOpen, rightOpen, closeLeft]);

  return (
    <div className="app">
      <TopBar />
      <div className="workspace">
        <div className="workspace__body">
          {leftOpen ? <LeftPanel /> : <PanelRail side="left" onOpen={toggleLeft} />}
          <main className="workspace__main">
            <MapPlate />
          </main>
          {rightOpen ? <RightPanel /> : <PanelRail side="right" onOpen={toggleRight} />}
          {(leftOpen || rightOpen) && (
            <button
              type="button"
              className="drawer-backdrop"
              aria-label="Закрыть панель"
              tabIndex={-1}
              onClick={() => {
                closeLeft();
                closeRight();
              }}
            />
          )}
        </div>
        <BottomBar />
      </div>
      <Toasts />
    </div>
  );
}

function PanelRail({ side, onOpen }: { side: 'left' | 'right'; onOpen: () => void }) {
  const isLeft = side === 'left';
  return (
    <button
      type="button"
      className={`panel-rail panel-rail--${side}`}
      onClick={onOpen}
      aria-label={isLeft ? 'Открыть журнал исследования' : 'Открыть досье объекта'}
      title={isLeft ? 'Открыть журнал' : 'Открыть досье'}
    >
      {isLeft ? (
        <PanelLeftOpen size={15} aria-hidden="true" />
      ) : (
        <PanelRightOpen size={15} aria-hidden="true" />
      )}
      <span>{isLeft ? 'Журнал' : 'Досье'}</span>
    </button>
  );
}
