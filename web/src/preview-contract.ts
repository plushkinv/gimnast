/** Preview data uses generated Python response types, never a second schema. */
type JsonBody<T> = T extends { content: { 'application/json': infer Body } } ? Body : never;
type Responses<T> = T extends { get: { responses: infer R } } ? R : never;
type Entry<Path extends string, R> = { [Status in keyof R]: Status extends number
  ? { route: Path; url?: string; status: Status; body: JsonBody<R[Status]> } : never }[keyof R];
export type PreviewEntry<Paths> = { [Path in keyof Paths]: Path extends string
  ? Entry<Path, Responses<Paths[Path]>> : never }[keyof Paths];
export type PreviewFixtures = Record<string, readonly { route: string; url?: string; status: number; body: unknown }[]>;
export function definePreview<Paths>() {
  return <T extends Record<string, readonly PreviewEntry<Paths>[]>>(scenarios: T): T => scenarios;
}
export function fixtureResponse(fixtures: PreviewFixtures, scenario: string, request: Request): Response | undefined {
  const entries = fixtures[scenario] || (scenario ? undefined : fixtures.default);
  if (!entries) return;
  if (entries.length > 100 || JSON.stringify(entries).length > 1024 * 1024) throw new Error('Preview fixture exceeds limits');
  const url = new URL(request.url); url.searchParams.sort();
  const key = url.pathname + url.search;
  for (const entry of entries) {
    const expected = new URL(entry.url || entry.route, 'https://preview.invalid'); expected.searchParams.sort();
    if (expected.origin !== 'https://preview.invalid' || !entry.route.startsWith('/') || entry.route.startsWith('//')) throw new Error('Invalid preview route');
    const pattern = entry.route.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\{[^}]+\}/g, '[^/]+');
    if (!new RegExp('^' + pattern + '$').test(expected.pathname)) throw new Error('Preview URL differs from generated route');
    if (expected.pathname + expected.search !== key) continue;
    if (!Number.isInteger(entry.status) || entry.status < 200 || entry.status > 599) throw new Error('Invalid preview status');
    return new Response(request.method === 'HEAD' || [204, 205, 304].includes(entry.status) ? null : JSON.stringify(entry.body),
      { status: entry.status, headers: { 'Content-Type': 'application/json' } });
  }
}
