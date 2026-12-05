import ru from './locales/ru.json';
import en from './locales/en.json';
import { translate } from './localization';
export const t = (key: string, values: Record<string, unknown> = {}) => translate({ ru, en }, key, values);
