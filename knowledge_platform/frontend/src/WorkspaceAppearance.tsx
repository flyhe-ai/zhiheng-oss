import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { applyWorkspacePalette, workspaceThemes } from './workspaceTheme';
import type { WorkspaceMode } from './workspaceTheme';

const preferenceKey = 'zhiheng-oss.appearance';
const AppearanceContext = createContext<{
  mode: WorkspaceMode;
  setMode: (mode: WorkspaceMode) => void;
  motion: boolean;
  setMotion: (enabled: boolean) => void;
} | null>(null);

export function useWorkspaceAppearance() {
  const appearance = useContext(AppearanceContext);
  if (!appearance) throw new Error('Missing workspace appearance provider');
  return appearance;
}

export function WorkspaceAppearance({ children }: {children: ReactNode}) {
  // The entry document applies the URL or saved preference before the first paint.
  const [mode, setCurrentMode] = useState<WorkspaceMode>(() =>
    document.documentElement.dataset.classicTheme === 'dark' ? 'dark' : 'light'
  );
  const [motion, setMotionState] = useState(() => new URLSearchParams(location.search).get('ui') === 'motion');
  const palette = motion ? 'motion' : mode;
  useLayoutEffect(() => { applyWorkspacePalette(document.documentElement, palette); }, [palette]);

  const setMotion = useCallback((enabled: boolean) => {
    const url = new URL(location.href);
    if (enabled) url.searchParams.set('ui', 'motion');
    else url.searchParams.delete('ui');
    history.replaceState(history.state, '', url);
    setMotionState(enabled);
  }, []);

  const setMode = useCallback((next: WorkspaceMode) => {
    if (new URLSearchParams(location.search).get('ui') === 'motion') setMotion(false);
    setCurrentMode(next);
    try { localStorage.setItem(preferenceKey, next); } catch { /* Storage is optional. */ }
    const url = new URL(location.href);
    if (url.searchParams.has('theme')) {
      url.searchParams.set('theme', next);
      history.replaceState(history.state, '', url.pathname + url.search + url.hash);
    }
  }, [setMotion]);

  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== preferenceKey && event.key !== null) return;
      const explicit = new URLSearchParams(location.search).get('theme');
      if (explicit === 'light' || explicit === 'dark') return;
      setCurrentMode(event.newValue === 'dark' ? 'dark' : 'light');
    };
    const followLocation = () => {
      const params = new URLSearchParams(location.search);
      setMotionState(params.get('ui') === 'motion');
      const explicit = params.get('theme');
      if (explicit === 'light' || explicit === 'dark') setCurrentMode(explicit);
      else {
        try { setCurrentMode(localStorage.getItem(preferenceKey) === 'dark' ? 'dark' : 'light'); }
        catch { /* Keep the current mode when storage is unavailable. */ }
      }
    };
    window.addEventListener('storage', sync);
    window.addEventListener('popstate', followLocation);
    return () => {
      window.removeEventListener('storage', sync);
      window.removeEventListener('popstate', followLocation);
    };
  }, []);

  return <AppearanceContext.Provider value={{mode, setMode, motion, setMotion}}>
    <ConfigProvider locale={zhCN} theme={workspaceThemes[palette]} button={{autoInsertSpace: false}}>
      {children}
    </ConfigProvider>
  </AppearanceContext.Provider>;
}
