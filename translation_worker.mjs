import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [modelDirectory, runtimeDirectory] = process.argv.slice(2);
const { BatchTranslator, TranslatorBacking } = await import(pathToFileURL(join(runtimeDirectory, 'translator.js')));
const options = { batchSize: 64, cacheSize: 0, workers: 1 };

let input = '';
for await (const chunk of process.stdin.setEncoding('utf8')) {
  input += chunk;
}
const { source, target, texts, modelPairs } = JSON.parse(input);
// A running Radar may still send requests from the previous Python worker client.
const pairs = modelPairs ?? (source === 'en' || target === 'en'
  ? [[source, target]]
  : [[source, 'en'], ['en', target]]);
const registry = pairs.map(([from, to]) => ({ from, to }));

class LocalModels extends TranslatorBacking {
  async loadModelRegistry() {
    return registry;
  }

  async loadTranslationModel({ from, to }) {
    const directory = join(modelDirectory, `${from}_${to}`);
    const filenames = await readdir(directory);
    const read = async (filename) => {
      const buffer = await readFile(join(directory, filename));
      return buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);
    };
    const [model, shortlist, vocabs] = await Promise.all([
      read(filenames.find((name) => name.startsWith('model.'))),
      read(filenames.find((name) => name.startsWith('lex.'))),
      Promise.all(filenames.filter((name) => name.endsWith('.spm')).sort().map(read)),
    ]);
    return { model, shortlist, vocabs };
  }
}

const translator = new BatchTranslator(options, new LocalModels(options));
try {
  const results = await Promise.all(texts.map(async (text) => {
    const result = await translator.translate({ from: source, to: target, text, html: false });
    return result.target.text.trim() || null;
  }));
  process.stdout.write(JSON.stringify(results));
} finally {
  translator.delete();
}
