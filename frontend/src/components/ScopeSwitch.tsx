import { Globe, MapPin } from 'lucide-react';
import { useAtlas } from '../state/AtlasContext';

/**
 * Global ↔ local scope switch. In global mode the local segment opens the last
 * visited research (or the demo sheet when nothing else exists yet).
 */
export function ScopeSwitch() {
  const { mode, workspace, workspaces, lastWorkspaceId, openGlobal, openLastLocal } = useAtlas();
  const lastKnown =
    (lastWorkspaceId ? workspaces.find((item) => item.id === lastWorkspaceId) : undefined) ??
    workspaces.find((item) => !item.is_demo) ??
    workspaces.find((item) => item.is_demo);
  const localLabel =
    mode === 'local' ? workspace?.title ?? 'Исследование' : lastKnown?.title ?? 'Локальное исследование';
  const localTitle =
    mode === 'local'
      ? `Текущее исследование: ${localLabel}`
      : lastKnown
        ? `Открыть локальное исследование «${lastKnown.title}»`
        : 'Открыть локальное исследование';

  return (
    <div className="scope-switch" role="group" aria-label="Режим карты">
      <button
        type="button"
        className={`scope-switch__btn ${mode === 'global' ? 'is-active' : ''}`}
        aria-pressed={mode === 'global'}
        onClick={() => {
          if (mode !== 'global') openGlobal();
        }}
        title="Глобальный атлас: все ваши исследования, кроме демо-набора"
      >
        <Globe size={14} aria-hidden="true" />
        <span>Глобальный</span>
      </button>
      <button
        type="button"
        className={`scope-switch__btn ${mode === 'local' ? 'is-active' : ''}`}
        aria-pressed={mode === 'local'}
        onClick={() => {
          if (mode !== 'local') openLastLocal();
        }}
        title={localTitle}
      >
        <MapPin size={14} aria-hidden="true" />
        <span className="scope-switch__label">Локально</span>
        <span className="scope-switch__name">{localLabel}</span>
      </button>
    </div>
  );
}
