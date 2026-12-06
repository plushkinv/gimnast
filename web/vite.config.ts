import { defineConfig } from 'vite';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { existsSync, readFileSync, readdirSync } from 'node:fs';

const root = fileURLToPath(new URL('.', import.meta.url));
const project = process.env.GIMNAST_UI_PROJECT || resolve(root, 'scaffold');
export default defineConfig({
  plugins: [{ name: 'project-localization', generateBundle() {
    const folder = resolve(project, 'locales');
    const catalogs = Object.fromEntries((existsSync(folder) ? readdirSync(folder).sort() : [])
      .filter(name => /^[A-Za-z0-9-]+\.json$/.test(name))
      .map(name => [name.slice(0, -5), JSON.parse(readFileSync(resolve(folder, name), 'utf8'))]));
    this.emitFile({ type: 'asset', fileName: 'project-localization.json', source: JSON.stringify({
      format_version: 1, catalogs, navigation: JSON.parse(readFileSync(resolve(project, 'project.json'), 'utf8')),
    }) });
  } }],
  root,
  base: './',
  publicDir: false,
  cacheDir: process.env.GIMNAST_VITE_CACHE || resolve(root, 'node_modules/.vite'),
  resolve: { alias: {
    '@gimnast/project': resolve(project, 'App.tsx'),
    '@gimnast/project-i18n': existsSync(resolve(project, 'i18n.ts')) ? resolve(project, 'i18n.ts') : resolve(root, 'src/project-i18n.ts'),
    '@gimnast/sdk': resolve(root, 'src/sdk.ts'),
    '@gimnast/preview': resolve(root, 'src/preview-contract.ts'),
    '@gimnast/project-preview': existsSync(resolve(project, 'preview.ts')) ? resolve(project, 'preview.ts') : resolve(root, 'src/preview-empty.ts'),
    '@gimnast/commerce': resolve(root, 'commerce/App.tsx'),
    'lucide-react': resolve(root, 'node_modules/lucide-react'),
    react: resolve(root, 'node_modules/react'),
    'react-dom': resolve(root, 'node_modules/react-dom'),
  } },
  build: {
    outDir: process.env.GIMNAST_UI_OUT || resolve(root, 'prebuilt'),
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: { input: { index: resolve(root, 'index.html'), preview: resolve(root, 'preview.html'), application: resolve(root, 'application.html') } },
  },
});
