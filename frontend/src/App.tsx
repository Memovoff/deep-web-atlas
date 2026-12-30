import { useEffect, useRef } from 'react';
import { LoaderCircle, PanelLeftOpen, PanelRightOpen } from 'lucide-react';
import { useAtlas } from './state/AtlasContext';
import { TopBar } from './components/TopBar';
import { LeftPanel } from './components/LeftPanel';
import { MapPlate } from './components/MapPlate';
import { RightPanel } from './components/RightPanel';
import { BottomBar } from './components/BottomBar';
import { Toasts } from './components/Toasts';
import { AuthScreen } from './components/AuthScreen';
import { BrandMark } from './components/BrandMark';

export default function App() {
  const { authLoading, user } = useAtlas();
  if (authLoading) {
    return (
      <div className="auth-shell">
        <main className="auth-card auth-card--loading" role="status" aria-live="polite">
          <div className="auth-brand">
            <BrandMark size={42} />
            <div>
              <p className="eyebrow">DEEP WEB ATLAS</p>
              <p className="auth-loading-line">
                <LoaderCircle size={16} className="spin" aria-hidden="true" />
                Проверяем сессию…
              </p>
            </div>
          </div>
        </main>
      </div>
    );
  }
  if (!user) return <AuthScreen />;
  return <AtlasApp />;
}

function AtlasApp() {
  const { leftOpen, rightOpen, toggleLeft, toggleRight, closeLeft, closeRight } = useAtlas();
  const drawerRef = useRef<{ side: 'left' | 'right' | null; trigger: HTMLElement | null }>({
    side: null,
    trigger: null,
  });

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

  // Drawer focus management on narrow screens: focus enters the open drawer,
  // Tab cycles inside it, and closing returns focus to the trigger or its rail.
  useEffect(() => {
    const narrow = window.innerWidth < 1240;
    const side: 'left' | 'right' | null = !narrow ? null : rightOpen ? 'right' : leftOpen ? 'left' : null;
    const previous = drawerRef.current;
    if (!side) {
      if (previous.side) {
        const prevSide = previous.side;
        drawerRef.current = { side: null, trigger: null };
        const trigger = previous.trigger;
        if (trigger && trigger.isConnected) {
          trigger.focus();
        } else {
          const rail = document.querySelector<HTMLElement>(
            prevSide === 'left' ? '.panel-rail--left' : '.panel-rail--right',
          );
          rail?.focus();
        }
      }
      return undefined;
    }
    if (previous.side === side) return undefined;
    drawerRef.current = {
      side,
      trigger: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    };
    const panel = document.getElementById(side === 'left' ? 'left-panel' : 'right-panel');
    if (!panel) return undefined;
    const initial = panel.querySelector<HTMLElement>('button[aria-label^="Свернуть"]');
    (initial ?? panel).focus();

    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return;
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
      } else if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [leftOpen, rightOpen]);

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
