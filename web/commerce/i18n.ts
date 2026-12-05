// App-owned translation policy. Add/import catalogs here when extending languages.
import { translate, getLanguage } from '@gimnast/sdk';
import ru from './locales/ru.json';
import en from './locales/en.json';
export const catalogs = { ru, en };
export const t = (key: string, values: Record<string, unknown> = {}, language = getLanguage()) => translate(catalogs, key, values, language);
