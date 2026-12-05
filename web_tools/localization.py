"""Project-owned catalogs and localized navigation bound to build inventory."""
from __future__ import annotations
import re
from localization import locale_candidates, normalize_locale
from web_tools.package import strict_json
from web_tools.paths import canonical

METADATA_FILE = 'project-localization.json'


def project_catalogs(files):
    result = {}
    for name, content in sorted(files.items()):
        match = re.fullmatch(r'locales/([A-Za-z0-9-]+)\.json', name)
        if not match:
            continue
        language = normalize_locale(match[1])
        values = strict_json(content)
        if language != match[1] or not isinstance(values, dict) or any(
            not isinstance(key, str) or not key or not isinstance(value, str) for key, value in values.items()
        ):
            raise ValueError('invalid project language catalog')
        result[language] = values
    return result


def translate(catalogs, key, language):
    for code in dict.fromkeys((*locale_candidates(language), *sorted(catalogs))):
        if key in catalogs.get(code, {}):
            return catalogs[code][key]
    raise ValueError('missing project translation: ' + key)


def validate_translations(files, declaration):
    catalogs = project_catalogs(files)
    keys = {item['title_key'] for category in ('pages', 'scenarios') for item in declaration[category] if 'title_key' in item}
    if catalogs:
        for name, data in files.items():
            if name.endswith(('.ts', '.tsx')):
                keys.update(re.findall(r'\bt\(\s*[\"\']([^\"\']+)[\"\']', data.decode('utf-8')))
    for key in keys:
        translate(catalogs, key, 'ru')
    return catalogs


def navigation(declaration, catalogs, language):
    return {**declaration, **{category: [
        {**item, 'title': translate(catalogs, item['title_key'], language)} if 'title_key' in item else dict(item)
        for item in declaration[category]
    ] for category in ('pages', 'scenarios')}}


def build_metadata(files):
    declaration = strict_json(files['project.json'])
    catalogs = validate_translations(files, declaration)
    return canonical({'format_version': 1, 'navigation': declaration, 'catalogs': catalogs})


def verify_metadata(sources, files):
    declaration = strict_json(sources['project.json'])
    required = any('title_key' in item for category in ('pages', 'scenarios') for item in declaration[category])
    if METADATA_FILE in files:
        if strict_json(files[METADATA_FILE]) != strict_json(build_metadata(sources)):
            raise ValueError('project localization does not match build metadata')
    elif required:
        raise ValueError('localized navigation requires verified build metadata')
