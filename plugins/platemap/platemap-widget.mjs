// Renders the `{platemap}` anywidget model (see `platemap.mjs`) as a grid of
// wells, one circle per well, filled by `Type` and labeled with the
// composition fields `platemap.mjs` picked out, on hover. Two layouts:
// 8x12 for a 96-well plate, 16x24 for a 384.
//
// Plain SVG/DOM, no React: unlike seqviz, nothing here needs a third-party
// rendering library. Colors are the `dataviz` skill's default categorical
// palette, slots 1-6 in its fixed order.

const ROWS_96 = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H'];
const COLS_96 = Array.from({ length: 12 }, (_, i) => i + 1);
const ROWS_384 = 'ABCDEFGHIJKLMNOP'.split('');
const COLS_384 = Array.from({ length: 24 }, (_, i) => i + 1);

const TYPE_ORDER = ['Sample', 'Standard', 'Blank', 'Control', 'Positive Control', 'Negative Control'];
// Six categories on a grid means any two can sit side by side, so this needs
// all-pairs CVD separation -- `validate_palette.js --pairs all` only clears
// that bar for the palette's first three slots. Past three, the dataviz
// skill says fold to "Other" or facet; neither fits a fixed six-value
// vocabulary, so a 96-well plate gives every well a `TYPE_CODE` text label
// too -- identity never rests on hue alone there. A 384-well plate's cells
// are too small for that code to stay legible, so it falls back to a
// line-pattern fill per type (`TYPE_PATTERN`) as the secondary channel
// instead, with the exact type still available on hover either way.
const TYPE_CODE = {
  Sample: 'SPL',
  Standard: 'STD',
  Blank: 'BLK',
  Control: 'CTL',
  'Positive Control': 'C+',
  'Negative Control': 'C-',
};
const TYPE_COLOR_VAR = {
  Sample: '--pm-type-sample',
  Standard: '--pm-type-standard',
  Blank: '--pm-type-blank',
  Control: '--pm-type-control',
  'Positive Control': '--pm-type-positive-control',
  'Negative Control': '--pm-type-negative-control',
};
const TYPE_PATTERN = {
  Sample: null, // solid: the common case stays visually quiet
  Standard: { angle: 45, gap: 5 },
  Blank: { angle: 135, gap: 5 },
  Control: { angle: 45, gap: 2.5 },
  'Positive Control': { angle: 135, gap: 2.5 },
  'Negative Control': { angle: 90, gap: 3 },
};

function canonicalType(raw) {
  const needle = String(raw ?? '').trim().toLowerCase();
  return TYPE_ORDER.find((t) => t.toLowerCase() === needle) ?? null;
}

const SVG_NS = 'http://www.w3.org/2000/svg';
function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

function patternId(type) {
  return `pm-texture-${type.replace(/\s+/g, '-').toLowerCase()}`;
}

function buildGrid96(svg, wells, { showTooltip, hideTooltip, isSelected, isFinding, onWellClick }) {
  const byWell = new Map(wells.map((w) => [`${w.row}${w.col}`, w]));
  const presentTypes = TYPE_ORDER.filter((t) => wells.some((w) => canonicalType(w.type) === t));

  const cell = 46;
  const padLeft = 32;
  const padTop = 32;
  const gridW = padLeft + COLS_96.length * cell + 12;
  const gridH = padTop + ROWS_96.length * cell + 12;
  const legendH = presentTypes.length ? 40 : 0;
  // Drawn first, in its own band above the grid, so a scientist reads the
  // legend before scrolling down to the wells it explains, not after.
  const gridTop = legendH;

  svg.setAttribute('viewBox', `0 0 ${gridW} ${gridH + legendH}`);

  if (presentTypes.length) {
    const ly = 20;
    let lx = padLeft;
    for (const type of presentTypes) {
      const sw = svgEl('circle', { cx: lx + 6, cy: ly, r: 6 });
      sw.style.setProperty('fill', `var(${TYPE_COLOR_VAR[type]})`);
      svg.appendChild(sw);
      const label = svgEl('text', { x: lx + 16, y: ly + 4, class: 'pm-legend-label' });
      label.textContent = `${TYPE_CODE[type]} ${type}`;
      svg.appendChild(label);
      lx += 28 + label.textContent.length * 5.5;
    }
  }

  COLS_96.forEach((c, i) => {
    const t = svgEl('text', { x: padLeft + i * cell + cell / 2, y: gridTop + padTop - 12, 'text-anchor': 'middle', class: 'pm-header-text' });
    t.textContent = String(c);
    svg.appendChild(t);
  });
  ROWS_96.forEach((r, i) => {
    const t = svgEl('text', { x: padLeft - 16, y: gridTop + padTop + i * cell + cell / 2 + 4, 'text-anchor': 'middle', class: 'pm-header-text' });
    t.textContent = r;
    svg.appendChild(t);
  });

  ROWS_96.forEach((r, ri) => {
    COLS_96.forEach((c, ci) => {
      const well = byWell.get(`${r}${c}`);
      const cx = padLeft + ci * cell + cell / 2;
      const cy = gridTop + padTop + ri * cell + cell / 2;
      const radius = cell * 0.36;
      const type = well ? canonicalType(well.type) : null;
      const classes = [well ? 'pm-well' : 'pm-well-empty'];
      if (well && isSelected?.(well)) classes.push('pm-well-selected');
      if (well && isFinding?.(well)) classes.push('pm-well-finding');
      const g = svgEl('g', { class: classes.join(' ') });
      const circle = svgEl('circle', { cx, cy, r: radius });
      circle.style.setProperty('fill', well ? `var(${type ? TYPE_COLOR_VAR[type] : '--pm-unknown'})` : 'var(--pm-empty)');
      g.appendChild(circle);
      if (well) {
        const code = svgEl('text', { x: cx, y: cy + 3, class: 'pm-code' });
        code.textContent = type ? TYPE_CODE[type] : (well.type || '?').slice(0, 4).toUpperCase();
        g.appendChild(code);
        g.addEventListener('pointerenter', (evt) => showTooltip(evt, well));
        g.addEventListener('pointermove', (evt) => showTooltip(evt, well));
        g.addEventListener('pointerleave', hideTooltip);
        if (onWellClick) g.addEventListener('click', (evt) => onWellClick(evt, well));
      }
      svg.appendChild(g);
    });
  });
}

function buildGrid384(svg, wells, { showTooltip, hideTooltip, isSelected, isFinding, onWellClick }) {
  const byWell = new Map(wells.map((w) => [`${w.row}${w.col}`, w]));
  const presentTypes = TYPE_ORDER.filter((t) => wells.some((w) => canonicalType(w.type) === t));

  const cell = 24;
  const padLeft = 28;
  const padTop = 24;
  const gridW = padLeft + COLS_384.length * cell + 10;
  const gridH = padTop + ROWS_384.length * cell + 10;
  const legendH = presentTypes.length ? 36 : 0;
  // Drawn first, in its own band above the grid, so a scientist reads the
  // legend before scrolling down to the wells it explains, not after.
  const gridTop = legendH;

  svg.setAttribute('viewBox', `0 0 ${gridW} ${gridH + legendH}`);

  const defs = svgEl('defs');
  for (const type of TYPE_ORDER) {
    const pattern = TYPE_PATTERN[type];
    if (!pattern) continue;
    const p = svgEl('pattern', {
      id: patternId(type), patternUnits: 'userSpaceOnUse', width: pattern.gap, height: pattern.gap,
      patternTransform: `rotate(${pattern.angle})`,
    });
    p.appendChild(svgEl('line', { x1: 0, y1: 0, x2: 0, y2: pattern.gap, class: 'pm-texture-line' }));
    defs.appendChild(p);
  }
  svg.appendChild(defs);

  if (presentTypes.length) {
    const ly = 18;
    let lx = padLeft;
    for (const type of presentTypes) {
      const sw = svgEl('circle', { cx: lx + 6, cy: ly, r: 7 });
      sw.style.setProperty('fill', `var(${TYPE_COLOR_VAR[type]})`);
      svg.appendChild(sw);
      if (TYPE_PATTERN[type]) {
        svg.appendChild(svgEl('circle', { cx: lx + 6, cy: ly, r: 7, fill: `url(#${patternId(type)})` }));
      }
      const label = svgEl('text', { x: lx + 17, y: ly + 4, class: 'pm-legend-label' });
      label.textContent = type;
      svg.appendChild(label);
      lx += 28 + label.textContent.length * 5.5;
    }
  }

  COLS_384.forEach((c, i) => {
    if (c % 2 !== 1) return; // every other number, else it is unreadable at this density
    const t = svgEl('text', { x: padLeft + i * cell + cell / 2, y: gridTop + padTop - 8, 'text-anchor': 'middle', class: 'pm-header-text pm-header-text-dense' });
    t.textContent = String(c);
    svg.appendChild(t);
  });
  ROWS_384.forEach((r, i) => {
    const t = svgEl('text', { x: padLeft - 10, y: gridTop + padTop + i * cell + cell / 2 + 3, 'text-anchor': 'middle', class: 'pm-header-text pm-header-text-dense' });
    t.textContent = r;
    svg.appendChild(t);
  });

  ROWS_384.forEach((r, ri) => {
    COLS_384.forEach((c, ci) => {
      const well = byWell.get(`${r}${c}`);
      const cx = padLeft + ci * cell + cell / 2;
      const cy = gridTop + padTop + ri * cell + cell / 2;
      const radius = cell * 0.4;
      const type = well ? canonicalType(well.type) : null;
      const classes = [well ? 'pm-well' : 'pm-well-empty'];
      if (well && isSelected?.(well)) classes.push('pm-well-selected');
      if (well && isFinding?.(well)) classes.push('pm-well-finding');
      const g = svgEl('g', { class: classes.join(' ') });
      const circle = svgEl('circle', { cx, cy, r: radius });
      circle.style.setProperty('fill', well ? `var(${type ? TYPE_COLOR_VAR[type] : '--pm-unknown'})` : 'var(--pm-empty)');
      g.appendChild(circle);
      if (well && type && TYPE_PATTERN[type]) {
        g.appendChild(svgEl('circle', { cx, cy, r: radius, fill: `url(#${patternId(type)})` }));
      }
      if (well) {
        g.addEventListener('pointerenter', (evt) => showTooltip(evt, well));
        g.addEventListener('pointermove', (evt) => showTooltip(evt, well));
        g.addEventListener('pointerleave', hideTooltip);
        if (onWellClick) g.addEventListener('click', (evt) => onWellClick(evt, well));
      }
      svg.appendChild(g);
    });
  });
}

function render({ model, el }) {
  const experiment = model.get('experiment') ?? '';
  const height = model.get('height') ?? '560px';
  const plateSize = model.get('plateSize') === 384 ? 384 : 96;

  // Selection and click handling are additive: a plain `render()` call with
  // no selection support in the model (the published MyST path, read-only)
  // still works, since `isSelected`/`onWellClick` degrade to no-ops there.
  // The app passes a model whose `set`/`on`/`save_changes` are real, so
  // clicking a well updates `selection` and an external host (the chat
  // panel, the edit side-panel) can react to the same `change:selection`
  // event this file fires.
  let selection = new Set(model.get('selection') ?? []);
  const canEdit = typeof model.set === 'function' && typeof model.save_changes === 'function';

  function wellKey(well) {
    return `${well.row}${well.col}`;
  }
  function isSelected(well) {
    return selection.has(wellKey(well));
  }
  // `findings` is an array of {level, message, wells: [...]}, set by whatever
  // last called the shared write-and-check function (app/server.py today,
  // the assistant's own tool use from chunk 4 on). Read-only: clicking a
  // well never changes this, only a fresh write-and-check result does.
  function hasFinding(well) {
    const key = wellKey(well);
    return (model.get('findings') ?? []).some((f) => f.wells?.includes(key));
  }
  function onWellClick(evt, well) {
    if (!canEdit) return;
    const key = wellKey(well);
    if (evt.shiftKey) {
      selection = new Set(selection);
      if (selection.has(key)) selection.delete(key);
      else selection.add(key);
    } else {
      selection = new Set([key]);
    }
    model.set('selection', Array.from(selection));
    model.save_changes();
  }

  const root = document.createElement('div');
  root.className = 'pm-root';
  root.style.cssText = `position:relative; width:100%; height:${
    typeof height === 'number' ? `${height}px` : height
  }; display:flex; flex-direction:column; font-family:system-ui,-apple-system,"Segoe UI",sans-serif;`;

  const style = document.createElement('style');
  style.textContent = `
    .pm-root {
      --pm-surface: #fcfcfb;
      --pm-ink: #0b0b0b;
      --pm-ink-secondary: #52514e;
      --pm-ink-muted: #898781;
      --pm-gridline: #e1e0d9;
      --pm-empty: #fcfcfb;
      --pm-unknown: #c3c2b7;
      --pm-type-sample: #2a78d6;
      --pm-type-standard: #eb6834;
      --pm-type-blank: #1baf7a;
      --pm-type-control: #eda100;
      --pm-type-positive-control: #e87ba4;
      --pm-type-negative-control: #008300;
      --pm-selection: #2563eb;
    }
    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="nucleus-graph"]) .pm-root {
        --pm-surface: #1a1a19;
        --pm-ink: #ffffff;
        --pm-ink-secondary: #c3c2b7;
        --pm-ink-muted: #898781;
        --pm-gridline: #2c2c2a;
        --pm-empty: #1a1a19;
        --pm-unknown: #52514e;
        --pm-type-sample: #3987e5;
        --pm-type-standard: #d95926;
        --pm-type-blank: #199e70;
        --pm-type-control: #c98500;
        --pm-type-positive-control: #d55181;
        --pm-type-negative-control: #008300;
        --pm-selection: #60a5fa;
      }
    }
    :root[data-theme="dark"] .pm-root {
      --pm-surface: #1a1a19;
      --pm-ink: #ffffff;
      --pm-ink-secondary: #c3c2b7;
      --pm-ink-muted: #898781;
      --pm-gridline: #2c2c2a;
      --pm-empty: #1a1a19;
      --pm-unknown: #52514e;
      --pm-type-sample: #3987e5;
      --pm-type-standard: #d95926;
      --pm-type-blank: #199e70;
      --pm-type-control: #c98500;
      --pm-type-positive-control: #d55181;
      --pm-type-negative-control: #008300;
      --pm-selection: #60a5fa;
    }
    .pm-root svg { background: var(--pm-surface); width: 100%; height: 100%; }
    .pm-root .pm-header-text { fill: var(--pm-ink-muted); font-size: 11px; }
    .pm-root .pm-header-text-dense { font-size: 7px; }
    .pm-root .pm-well circle { stroke: var(--pm-gridline); stroke-width: 1; cursor: pointer; }
    .pm-root .pm-well-empty circle { fill: var(--pm-empty); stroke-dasharray: 2 2; }
    .pm-root .pm-well.pm-well-selected circle { stroke: var(--pm-selection); stroke-width: 3; }
    .pm-root .pm-well.pm-well-finding circle { stroke: var(--pm-finding, #eda100); stroke-width: 2; stroke-dasharray: 3 2; }
    .pm-root .pm-well.pm-well-finding.pm-well-selected circle { stroke: var(--pm-selection); stroke-dasharray: 3 2; }
    .pm-root .pm-code {
      font-size: 8.5px; font-weight: 600; fill: #ffffff; text-anchor: middle;
      paint-order: stroke; stroke: rgba(0,0,0,0.45); stroke-width: 2px; pointer-events: none;
    }
    .pm-root .pm-texture-line { stroke: rgba(0,0,0,0.4); stroke-width: 1; }
    .pm-root .pm-legend-label { fill: var(--pm-ink-secondary); font-size: 11px; }
    .pm-root .pm-title { font-size: 13px; font-weight: 600; color: var(--pm-ink-secondary); margin-bottom: 4px; }
    .pm-root .pm-tooltip {
      position: absolute; pointer-events: none; z-index: 10;
      background: var(--pm-ink); color: var(--pm-surface);
      padding: 6px 8px; border-radius: 4px; font-size: 12px; line-height: 1.4;
      max-width: 240px; opacity: 0; transform: translate(-50%, -100%);
      transition: opacity 0.08s ease; white-space: nowrap;
    }
    .pm-root .pm-tooltip > div:first-child { font-weight: 600; }
  `;
  root.appendChild(style);

  if (experiment) {
    const title = document.createElement('div');
    title.className = 'pm-title';
    title.textContent = experiment;
    root.appendChild(title);
  }

  const svg = svgEl('svg', {
    role: 'img',
    'aria-label': `${plateSize}-well plate map${experiment ? ` for ${experiment}` : ''}`,
  });

  const tooltip = document.createElement('div');
  tooltip.className = 'pm-tooltip';
  root.appendChild(tooltip);

  function showTooltip(evt, well) {
    tooltip.replaceChildren();
    const lines = [
      `Well ${well.row}${well.col}`,
      well.name,
      canonicalType(well.type) ?? well.type ?? '(no type)',
      ...well.fields.filter((f) => f.value !== '').map((f) => `${f.label}: ${f.value}`),
    ].filter(Boolean);
    for (const text of lines) {
      const line = document.createElement('div');
      line.textContent = text;
      tooltip.appendChild(line);
    }
    const rect = root.getBoundingClientRect();
    tooltip.style.left = `${evt.clientX - rect.left}px`;
    tooltip.style.top = `${evt.clientY - rect.top - 8}px`;
    tooltip.style.opacity = '1';
  }
  function hideTooltip() {
    tooltip.style.opacity = '0';
  }

  const gridHandlers = { showTooltip, hideTooltip, isSelected, isFinding: hasFinding, onWellClick };
  function draw() {
    svg.replaceChildren();
    const currentWells = model.get('wells') ?? [];
    if (plateSize === 384) {
      buildGrid384(svg, currentWells, gridHandlers);
    } else {
      buildGrid96(svg, currentWells, gridHandlers);
    }
  }
  draw();

  // Re-draw whenever selection or well data changes, whether the change
  // came from a click here or from an external edit (the app's side panel,
  // eventually the chat session) calling `model.set` on the same model.
  // `change:<name>` matches the event naming anywidget itself uses, so a
  // real anywidget model works here with no change to this file.
  model.on?.('change:selection', draw);
  model.on?.('change:wells', draw);
  model.on?.('change:findings', draw);

  root.appendChild(svg);
  el.appendChild(root);

  return () => {
    model.off?.('change:selection', draw);
    model.off?.('change:wells', draw);
    model.off?.('change:findings', draw);
  };
}

export default { render };
