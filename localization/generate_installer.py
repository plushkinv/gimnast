"""Regenerate the self-contained Bash catalog from the editable JSON sources."""
from pathlib import Path
import json
import re
import shlex

ROOT = Path(__file__).resolve().parent.parent


def generate():
    lines = ['# BEGIN GENERATED INSTALLER CATALOG', 'installer_text() {', '    local key="$1"; shift',
             '    case "${INSTALL_LANGUAGE%%-*}:$key" in']
    catalogs = {code: json.loads((ROOT/'locales'/code/'installer.json').read_text(encoding='utf-8')) for code in ('ru', 'en')}
    if catalogs['ru'].keys() != catalogs['en'].keys():
        raise ValueError('installer catalogs must contain identical keys')
    for code, catalog in catalogs.items():
        for key, value in catalog.items():
            arguments = []
            def parameter(match):
                arguments.append('"${' + str(int(match[1])+1) + '}"')
                return '%s'
            format_string = re.sub(r'\{p(\d+)\}', parameter, value.replace('%', '%%').replace('\\', '\\\\'))
            lines.append('        '+code+':'+key+') printf '+shlex.quote(format_string)+' '+ ' '.join(arguments)+' ;;')
    lines += ['        *) if [ "$INSTALL_LANGUAGE" != ru ]; then INSTALL_LANGUAGE=ru installer_text "$key" "$@"; else return 1; fi ;;',
              '    esac', '}', '# END GENERATED INSTALLER CATALOG']
    path = ROOT/'install.sh'
    source = path.read_text(encoding='utf-8')
    source = re.sub(r'# BEGIN GENERATED INSTALLER CATALOG[\s\S]*?# END GENERATED INSTALLER CATALOG', lambda _: '\n'.join(lines), source)
    path.write_text(source, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    generate()
