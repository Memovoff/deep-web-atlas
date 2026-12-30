import { useCallback, useState } from 'react';
import {
  LogOut,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  Sun,
  UserRound,
} from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';
import { BrandMark } from './BrandMark';
import { ScopeSwitch } from './ScopeSwitch';
import { SearchBox } from './SearchBox';
import { AccountDialog } from './AccountDialog';

export function TopBar() {
  const {
    user,
    logout,
    openGlobal,
    openLeftTab,
    leftOpen,
    rightOpen,
    toggleLeft,
    toggleRight,
    theme,
    toggleTheme,
  } = useAtlas();
  const [accountOpen, setAccountOpen] = useState(false);
  const closeAccount = useCallback(() => setAccountOpen(false), []);

  const focusNewWorkspace = () => {
    openLeftTab('research');
    window.requestAnimationFrame(() => {
      const element = document.getElementById('new-workspace-title');
      if (element instanceof HTMLInputElement) {
        element.focus();
        element.scrollIntoView({ block: 'nearest' });
      }
    });
  };

  return (
    <header className="topbar">
      <button
        type="button"
        className="brand"
        onClick={openGlobal}
        title="К глобальному атласу"
      >
        <BrandMark size={36} />
        <span className="brand__text">
          <span className="brand__name">Deep Web Atlas</span>
          <span className="brand__tag">атлас публичного веба</span>
        </span>
      </button>

      <div className="topbar__scope">
        <ScopeSwitch />
      </div>

      <div className="topbar__search">
        <SearchBox />
      </div>

      <div className="topbar__actions">
        <button
          type="button"
          className="btn btn--primary btn--sm topbar__new"
          onClick={focusNewWorkspace}
          aria-label="Новое исследование"
          title="Новое исследование"
        >
          <Plus size={15} aria-hidden="true" />
          <span className="btn__label">Новое исследование</span>
        </button>
        <span className="topbar__divider" aria-hidden="true" />
        {user && (
          <>
            <button
              type="button"
              className="accountbtn"
              onClick={() => setAccountOpen(true)}
              aria-label={`Аккаунт: ${user.display_name}`}
              title={`${user.display_name} · ${user.email}`}
            >
              <UserRound size={15} aria-hidden="true" />
              <span className="accountbtn__name">{user.display_name}</span>
            </button>
            <button
              type="button"
              className="iconbtn account-quick-logout"
              onClick={() => void logout()}
              aria-label="Выйти из аккаунта"
              title="Выйти"
            >
              <LogOut size={17} aria-hidden="true" />
            </button>
          </>
        )}
        <button
          type="button"
          className={`iconbtn ${leftOpen ? 'is-active' : ''}`}
          onClick={toggleLeft}
          aria-pressed={leftOpen}
          aria-label={leftOpen ? 'Скрыть журнал исследования' : 'Показать журнал исследования'}
          title={leftOpen ? 'Скрыть журнал' : 'Показать журнал'}
        >
          {leftOpen ? (
            <PanelLeftClose size={18} aria-hidden="true" />
          ) : (
            <PanelLeftOpen size={18} aria-hidden="true" />
          )}
        </button>
        <button
          type="button"
          className={`iconbtn ${rightOpen ? 'is-active' : ''}`}
          onClick={toggleRight}
          aria-pressed={rightOpen}
          aria-label={rightOpen ? 'Скрыть досье объекта' : 'Показать досье объекта'}
          title={rightOpen ? 'Скрыть досье' : 'Показать досье'}
        >
          {rightOpen ? (
            <PanelRightClose size={18} aria-hidden="true" />
          ) : (
            <PanelRightOpen size={18} aria-hidden="true" />
          )}
        </button>
        <button
          type="button"
          className="iconbtn"
          onClick={toggleTheme}
          aria-label={theme === 'day' ? 'Включить ночную съёмку' : 'Включить дневной свет'}
          title={theme === 'day' ? 'Ночная съёмка' : 'Дневной свет'}
        >
          {theme === 'day' ? <Moon size={17} aria-hidden="true" /> : <Sun size={17} aria-hidden="true" />}
        </button>
      </div>
      <AccountDialog open={accountOpen} onClose={closeAccount} />
    </header>
  );
}
