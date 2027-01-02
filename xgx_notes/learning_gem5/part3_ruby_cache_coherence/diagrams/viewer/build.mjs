import { build } from 'esbuild';
import { readFile, writeFile } from 'node:fs/promises';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const [input, output] = process.argv.slice(2);
if (!input || !output) throw new Error('Usage: node build.mjs GRAPH.json OUTPUT.html');
if (resolve(input) === resolve(output)) throw new Error('Output must not overwrite input');
const data = JSON.parse(await readFile(input, 'utf8'));
if (data.schema !== 1 || !Array.isArray(data.nodes) || !Array.isArray(data.edges) || !Array.isArray(data.unresolved)) {
  throw new Error('Expected normalized schema 1 graph from normalize.py');
}
const directory = dirname(fileURLToPath(import.meta.url));
const result = await build({
  entryPoints: [resolve(directory, 'app.jsx')], bundle: true, minify: true,
  write: false, outdir: 'virtual-output', format: 'iife', jsx: 'automatic',
  define: {'process.env.NODE_ENV': '"production"'}, legalComments: 'inline'
});
const js = result.outputFiles.find(file => file.path.endsWith('.js')).text;
const css = result.outputFiles.find(file => file.path.endsWith('.css')).text;
const payload = JSON.stringify(data).replaceAll('<', '\\u003c');
const html = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>OpenAS Class Explorer</title><style>'+css.replace(/<\/style/gi,'<\\/style')+'</style></head><body><div id="root"></div><script type="application/json" id="graph">'+payload+'</script><script>'+js.replace(/<\/script/gi,'<\\/script')+'</script></body></html>';
await writeFile(output, html, {encoding:'utf8', flag:'wx'});
console.log('Created '+output);
