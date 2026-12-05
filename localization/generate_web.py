"""Copy release catalogs into editable template trees and the core bundle."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent.parent
PROJECT_HELPER = '''// App-owned translation policy. Add/import catalogs here when extending languages.
import { translate, getLanguage } from '@gimnast/sdk';
import ru from './locales/ru.json';
import en from './locales/en.json';
export const catalogs = { ru, en };
export const t = (key: string, values: Record<string, unknown> = {}, language = getLanguage()) => translate(catalogs, key, values, language);
'''


def generate():
    for language in ('ru', 'en'):
        for family, folders in (
            ('shell', ['src/locales']),
            ('app', ['src/app-locales', 'scaffold/locales', 'commerce/locales', 'application/locales']),
        ):
            content = (ROOT/'locales'/language/('web_'+family+'.json')).read_text(encoding='utf-8')
            for folder in folders:
                target = ROOT/'web'/folder/(language+'.json')
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding='utf-8', newline='\n')
    for template in ('scaffold', 'commerce', 'application'):
        (ROOT/'web'/template/'i18n.ts').write_text(PROJECT_HELPER, encoding='utf-8', newline='\n')
    (ROOT/'web/src/project-i18n.ts').write_text(PROJECT_HELPER.replace("'@gimnast/sdk'", "'./localization'").replace('./locales/', './app-locales/'), encoding='utf-8', newline='\n')


if __name__ == '__main__':
    generate()
