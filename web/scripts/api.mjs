import { readFile, writeFile } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import openapiTS, { astToString } from 'openapi-typescript';

const root = fileURLToPath(new URL('../../', import.meta.url));
const check = process.argv.includes('--check');
execFileSync(process.env.GIMNAST_PYTHON || 'python', ['-m', 'web_api.openapi', ...(check ? ['--check'] : [])], {
  cwd: root, stdio: 'inherit',
});
const output = new URL('../src/api.generated.ts', import.meta.url);
const content = '// Generated from Python annotations. Run npm run api:generate.\n'
  + astToString(await openapiTS(new URL('../openapi.json', import.meta.url), { defaultNonNullable: false }));
if (check) {
  if (await readFile(output, 'utf8') !== content) throw new Error('TypeScript API artifact is stale');
} else {
  await writeFile(output, content);
}
