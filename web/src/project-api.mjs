/** Generate or verify the client from an exported Python schema, without a server. */
import { readFile, writeFile, access } from 'node:fs/promises';
import { resolve } from 'node:path';
import openapiTS, { astToString } from 'openapi-typescript';
const project = resolve(process.argv[2]);
const schemaFile = resolve(project, 'openapi.json');
try { await access(schemaFile); } catch { process.exit(0); }
const schema = JSON.parse(await readFile(schemaFile, 'utf8'));
function check(value) {
  if (!value || typeof value !== 'object') return;
  if ('$ref' in value && (typeof value.$ref !== 'string' || !value.$ref.startsWith('#/'))) throw new Error('Project schema requires local references');
  Object.values(value).forEach(check);
}
check(schema);
const content = '// Generated from Python annotations. Do not edit.\n' + astToString(await openapiTS(schema, { defaultNonNullable: false }));
const file = resolve(project, 'api.generated.ts');
if (process.argv.includes('--write')) await writeFile(file, content);
else if (await readFile(file, 'utf8') !== content) throw new Error('Project TypeScript contract is stale; regenerate from checked Python OpenAPI');
