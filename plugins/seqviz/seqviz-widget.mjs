// Renders one sequence with SeqViz. react and react-dom use the same
// specifiers seqviz@3.10.24 uses for its own peer dependencies, so esm.sh
// serves one copy of React, not two (two copies break rendering). If seqviz
// is upgraded, re-derive these from its new peerDependencies range.
import React from 'https://esm.sh/react@^16.8.6%20||%20^17.0.0%20||%20^18.0.0%20||%20^19.0.0?target=es2022';
import { createRoot } from 'https://esm.sh/react-dom@^16.8.6%20||%20^17.0.0%20||%20^18.0.0%20||%20^19.0.0/client?target=es2022';
import * as seqvizMod from 'https://esm.sh/seqviz@3.10.24';
// SeqViz's own `file` prop breaks on esm.sh: it calls parseFile on a namespace
// import of seqparse, but esm.sh gives seqparse only a default export. So the
// file is parsed here, with the version seqviz@3.10.24 asks for (^0.2.2), and
// SeqViz gets the parsed seq and annotations, as devstudio-board's does. On
// esm.sh seqparse's default export is its async parse function, which reads
// the format from `fileName`'s extension.
import seqparse from 'https://esm.sh/seqparse@0.2.2';

// seqviz has no named ESM export on esm.sh, so resolve `.SeqViz` at runtime.
const SeqViz = seqvizMod.SeqViz ?? seqvizMod.default?.SeqViz ?? seqvizMod.default;

async function render({ model, el }) {
  const name = model.get('name') || '';
  const file = model.get('file') || '';
  const viewer = model.get('viewer') || 'both';
  const height = model.get('height') || '500px';

  const fileName = model.get('fileName') || `${name || 'sequence'}.gbk`;
  // One object ({name, seq, annotations, type}), or a list of them.
  const result = await seqparse(file, { fileName });
  const parsed = (Array.isArray(result) ? result[0] : result) ?? {};

  const container = document.createElement('div');
  container.style.height = typeof height === 'number' ? `${height}px` : height;
  el.appendChild(container);

  const reactRoot = createRoot(container);
  reactRoot.render(
    React.createElement(SeqViz, {
      name: parsed.name || name,
      seq: parsed.seq || '',
      annotations: parsed.annotations || [],
      viewer,
      style: { height: '100%' },
    }),
  );
  return () => reactRoot.unmount();
}

export default { render };
