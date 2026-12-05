// App-owned translation policy. Add/import catalogs here when extending languages.
import { translate, getLanguage } from './localization';
import ru from './app-locales/ru.json';
import en from './app-locales/en.json';
export const catalogs = { ru, en };
export const t = (key: string, values: Record<string, unknown> = {}, language = getLanguage()) => translate(catalogs, key, values, language);
