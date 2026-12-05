"""Embed recovery UI translations in the autonomous runner copied to snapshots."""
from pathlib import Path
import json, pprint, re
ROOT = Path(__file__).resolve().parent.parent
def generate():
    catalogs = {language: json.loads((ROOT/'locales'/language/'operations.json').read_text(encoding='utf-8')) for language in ('ru','en')}
    source = ROOT/'bot/services/update_rollback.py'
    content = source.read_text(encoding='utf-8')
    block = '# BEGIN GENERATED OPERATIONS CATALOG\n_OPERATION_CATALOGS = '+pprint.pformat(catalogs, width=140, sort_dicts=False)+'\n# END GENERATED OPERATIONS CATALOG'
    content = re.sub(r'# BEGIN GENERATED OPERATIONS CATALOG[\s\S]*?# END GENERATED OPERATIONS CATALOG',lambda _:block,content)
    source.write_text(content,encoding='utf-8',newline='\n')
if __name__ == '__main__': generate()
