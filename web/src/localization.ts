/** Shared string interpolation; application catalogs remain project-owned. */
export type Catalogs = Record<string, Record<string, string>>;
export function getLanguage(): string { return document.documentElement.dataset.gimnastLanguage || 'ru'; }
export function translate(catalogs: Catalogs, key: string, values: Record<string, unknown> = {}, language = getLanguage()): string {
  const order = [...new Set([language, language.split('-')[0], ...Object.keys(catalogs).sort()])];
  for (const code of order) {
    if (catalogs[code] && Object.hasOwn(catalogs[code], key)) {
      return catalogs[code][key].replace(/\{(\w+)\}/g, (placeholder, name: string) =>
        Object.hasOwn(values, name) ? String(values[name]) : placeholder);
    }
  }
  throw new Error('Missing translation: ' + key);
}
