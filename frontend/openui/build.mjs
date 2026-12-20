import { build } from 'esbuild';
import { readFile, writeFile, readdir } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.dirname(fileURLToPath(import.meta.url));
const out = path.resolve(root, '../../assets/openui');
const production = {
  'process.env.NODE_ENV': '"production"',
  'process.env.OPENUI_TELEMETRY_DISABLED': '"1"',
  'process.env.DO_NOT_TRACK': '"1"'
};
await build({ absWorkingDir: root, entryPoints: ['src/workbench.jsx'], outfile: `${out}/workbench.js`,
  loader: { '.woff2': 'dataurl', '.svg': 'dataurl' },
  bundle: true, minify: true, format: 'iife', platform: 'browser', target: ['es2020'],
  define: production, legalComments: 'inline', charset: 'utf8' });
const lock = JSON.parse(await readFile(`${root}/package-lock.json`));
const dependencies = {};
const licenses = [];
for (const [dir, info] of Object.entries(lock.packages)) {
  if (!dir || info.dev || info.optional) continue;
  dependencies[dir.replace(/^node_modules\//, '')] = info.version;
  for (const name of (await readdir(`${root}/${dir}`)).filter(n => /^(license|copying)(\.|$)/i.test(n))) {
    licenses.push(`${dir} / ${name}\n${await readFile(`${root}/${dir}/${name}`, 'utf8')}`);
  }
}
await writeFile(`${out}/THIRD_PARTY_LICENSES.txt`, licenses.join('\n\n'));
const sha256 = {};
for (const name of ['workbench.js', 'workbench.css']) {
  sha256[name] = createHash('sha256').update(await readFile(`${out}/${name}`)).digest('hex');
}
await writeFile(`${out}/build.json`, JSON.stringify({ dependencies, sha256 }, null, 2) + '\n');
console.log(`Built ${out}`);
