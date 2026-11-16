// `{seqviz}` embeds a sequence file (GenBank or FASTA) as an interactive
// plasmid map, the same way `{platemap}` embeds a platemap:
//
//   :::{seqviz} sequences/pOpen-deGFP.gbk
//   :height: 400px
//   :viewer: both
//   :::
//
// Modeled on devstudio-board's plugins/seqviz, with one difference: that one
// parses the file at build time with the `seqparse` npm package, which needs
// node_modules beside the plugin. This one passes the file's own text to the
// widget, and SeqViz parses it in the browser (its `file` prop), so the
// plugin has no dependencies of its own.
//
// As with the platemap, mystmd resolves an anywidget's `esm` against the
// document's own folder, so each container keeps a copy of seqviz-widget.mjs
// beside experiment.md (the app copies it when a sequence is first used).
import { readFileSync } from 'node:fs';

function collectNodes(tree, predicate, results = []) {
  if (predicate(tree)) results.push(tree);
  if (tree.children) tree.children.forEach((child) => collectNodes(child, predicate, results));
  return results;
}

const GITHUB_BLOB_URL = /^https:\/\/github\.com\/([^/]+)\/([^/]+)\/blob\/([^/]+)\/(.+)$/;

// A normal "view file on GitHub" link becomes the raw file link.
function toRawUrl(url) {
  const match = url.match(GITHUB_BLOB_URL);
  if (!match) return url;
  const [, owner, repo, ref, path] = match;
  return `https://raw.githubusercontent.com/${owner}/${repo}/${ref}/${path}`;
}

async function readSource(file) {
  if (/^https?:\/\//.test(file)) {
    const url = toRawUrl(file);
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText} for ${url}`);
    return res.text();
  }
  return readFileSync(file, 'utf8');
}

const seqVizDirective = {
  name: 'seqviz',
  doc: 'Render a GenBank or FASTA sequence file with SeqViz.',
  arg: { type: String, doc: 'Path or URL to the sequence file.' },
  options: {
    height: { type: String, doc: 'Height of the viewer (default 500px).' },
    viewer: { type: String, doc: 'linear | circular | both | both_flip (default both).' },
  },
  run(data) {
    return [
      {
        type: 'block',
        kind: 'seqviz',
        data: {
          import: './seqviz-widget.mjs',
          file: data.arg,
          viewer: data.options?.viewer ?? 'both',
          height: data.options?.height ?? '500px',
        },
        children: [],
      },
    ];
  },
};

const seqvizTransform = {
  name: 'seqviz-file',
  doc: 'Reads the sequence file and rewrites the block as a native anywidget node.',
  stage: 'document',
  plugin: () => async (tree) => {
    const nodes = collectNodes(tree, (n) => n.type === 'block' && n.kind === 'seqviz');
    await Promise.all(
      nodes.map(async (node) => {
        const { file, import: widgetImport, viewer, height } = node.data;
        try {
          const text = await readSource(file);
          const fileName = file.split('/').pop();
          const name = fileName.replace(/\.[^.]+$/, '');
          node.type = 'anywidget';
          node.esm = widgetImport;
          node.model = { name, fileName, file: text, viewer, height };
          node.id = Math.random().toString(36).slice(2, 10);
          delete node.kind;
          delete node.data;
          delete node.children;
        } catch (err) {
          console.error(`[seqviz] failed to load ${file}: ${err.message}`);
        }
      }),
    );
  },
};

export default {
  name: 'SeqViz Plugin for MyST Markdown',
  directives: [seqVizDirective],
  transforms: [seqvizTransform],
};
