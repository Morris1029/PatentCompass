import { readFile, mkdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import * as echarts from 'echarts';
import sharp from 'sharp';

// Accept JSON configuration only. Never evaluate JavaScript from report content.
const args = process.argv.slice(2);
const inputIndex = args.indexOf('--input');
const outputIndex = args.indexOf('--output');
const batchIndex = args.indexOf('--batch');
if ((!args[inputIndex + 1] || inputIndex < 0 || !args[outputIndex + 1] || outputIndex < 0)
    && (batchIndex < 0 || !args[batchIndex + 1])) {
  console.error('Usage: node render.mjs --input option.json --output chart.png | --batch manifest.json');
  process.exit(2);
}

sharp.cache(false);
sharp.concurrency(1);

async function render(input, destination) {
  let chart;
  try {
    const source = JSON.parse(await readFile(resolve(input), 'utf8'));
    const option = source.option ?? source;
    if (!option || typeof option !== 'object' || Array.isArray(option)) {
      throw new Error('Chart option must be a JSON object');
    }
    const width = source.option ? (source.width ?? 1200) : 1200;
    const height = source.option ? (source.height ?? 640) : 640;
    if (![width, height].every((value) => Number.isInteger(value) && value >= 200 && value <= 4096)) {
      throw new Error('Chart width and height must be integers between 200 and 4096');
    }
    chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width, height });
    chart.setOption({
      ...option,
      animation: false,
      backgroundColor: option.backgroundColor ?? '#ffffff',
      textStyle: { fontFamily: 'Noto Sans CJK SC, Microsoft YaHei, sans-serif', ...option.textStyle },
    });
    const svg = chart.renderToSVGString();
    const output = resolve(destination);
    await mkdir(dirname(output), { recursive: true });
    await sharp(Buffer.from(svg)).png().toFile(output);
    process.stdout.write(JSON.stringify({ output, width, height }) + '\n');
  } finally {
    chart?.dispose();
  }
}

try {
  if (batchIndex >= 0) {
    const entries = JSON.parse(await readFile(resolve(args[batchIndex + 1]), 'utf8'));
    if (!Array.isArray(entries) || entries.length > 16) {
      throw new Error('Invalid chart batch');
    }
    for (const entry of entries) {
      await render(entry.input, entry.output);
    }
  } else {
    await render(args[inputIndex + 1], args[outputIndex + 1]);
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
