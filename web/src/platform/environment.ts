/** Telegram viewport metadata affects presentation, never authorization. */
type Insets = { top: number; right: number; bottom: number; left: number };
declare global {
  interface Window { Telegram?: { WebApp: {
    initData: string; ready(): void; expand(): void; colorScheme?: 'light' | 'dark';
    viewportStableHeight?: number; safeAreaInset?: Insets; contentSafeAreaInset?: Insets;
    onEvent?(name: string, listener: () => void): void; offEvent?(name: string, listener: () => void): void;
    openLink?(url: string): void; openTelegramLink?(url: string): void;
  } } }
}
export function initialTheme(): 'light' | 'dark' {
  return window.Telegram?.WebApp.colorScheme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}
export function observeEnvironment() {
  const tg = window.Telegram?.WebApp;
  const update = () => {
    const style = document.documentElement.style;
    if (Number.isFinite(tg?.viewportStableHeight)) style.setProperty('--tg-viewport-stable-height', tg!.viewportStableHeight + 'px');
    for (const [name, values] of [['safe-area-inset', tg?.safeAreaInset], ['content-safe-area-inset', tg?.contentSafeAreaInset]] as const)
      for (const side of ['top', 'right', 'bottom', 'left'] as const) {
        const value = values?.[side];
        if (value != null && Number.isFinite(value) && value >= 0) style.setProperty(`--tg-${name}-${side}`, value + 'px');
      }
    document.documentElement.dataset.theme = initialTheme(); window.dispatchEvent(new Event('gimnast:appearance'));
  };
  const events = ['themeChanged', 'viewportChanged', 'safeAreaChanged', 'contentSafeAreaChanged'];
  events.forEach(name => tg?.onEvent?.(name, update)); update();
  return () => events.forEach(name => tg?.offEvent?.(name, update));
}
