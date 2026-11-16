// THE PROMISE.WITHRESOLVERS FIX. Vizarr's own bundle (by way of one of its
// dependencies, not this wrapper's own code) calls `Promise.withResolvers()`,
// an ES2024 addition. A pywebview desktop window uses the system's own
// WebKit, which on an older macOS predates Safari 17.4 and has no such
// method: every image load throws an unhandled rejection from inside
// vizarr's own bundle before it reads a single chunk, confirmed live in a
// real pywebview window (Web Inspector: "TypeError: Promise.withResolvers
// is not a function"). The channel panel and title still render, from an
// earlier, unaffected step, which is why this looks like a blank or
// mis-framed view rather than an obvious failure -- confirmed against a
// Chromium-based browser, where the same store and the same code render
// correctly without this patch, since `Promise.withResolvers` has been
// there since late 2023. Applied before vizarr's own module ever loads.
if (typeof Promise.withResolvers !== 'function') {
  Promise.withResolvers = function withResolvers() {
    let resolve, reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  };
}

// An anywidget-shaped wrapper around the vendored vizarr build in
// `vizarr-vendor/dist/`, for the Analyze microscopy panel (app/web/host.js)
// and for a devnote `:::{anywidget}` block once this file and
// `vizarr-vendor/` are copied into a container (see `create_container` in
// app/server.py).
//
// Adapted from nucleus-eng/devstudio-board's own `vizarr-viewer.mjs`
// (itself adapted from the upstream widget at
// curvenote.github.io/widgets/widgets/vizarr-viewer.js), with one change:
// that version still imports vizarr live from hms-dbmi.github.io at
// runtime; this one imports the vendored copy beside it instead, so
// nothing here reaches out to the network. The two fixes below are
// unchanged from that source.
//
// THE SHADOW-DOM FIX. Vizarr's control panel is built with Material-UI,
// which injects its rules as <style> tags in document.head. A host that
// mounts this widget inside a shadow root (mystmd's anywidget renderer does,
// for a built devnote) gets none of those rules across the shadow boundary:
// a slider renders 0x0, label only, and the panel paints under deck.gl's
// canvas, so a slider cannot even be dragged once it is made visible by
// other means. The fix mirrors both the Mui-named and the `data-jss`
// style tags into the shadow root, and keeps mirroring as Material-UI
// injects more of them lazily. `app/web/host.js` mounts this widget
// directly into the page, not inside a shadow root, so `mirrorWidgetStyles`
// is a no-op there.
function mirrorWidgetStyles(root) {
  if (!(root instanceof ShadowRoot)) return () => {};
  const seen = new WeakSet();
  const wanted = (node) =>
    node.hasAttribute('data-jss') || (node.textContent || '').includes('Mui');
  const copy = () => {
    for (const node of document.head.querySelectorAll('style')) {
      if (seen.has(node) || !wanted(node)) continue;
      seen.add(node);
      root.appendChild(node.cloneNode(true));
    }
  };
  copy();
  const observer = new MutationObserver(copy);
  observer.observe(document.head, { childList: true });
  return () => observer.disconnect();
}

// THE CONTRAST FIX. Vizarr reads a channel's starting color and contrast
// window only from the store's own `omero` metadata, and ignores whatever
// `addImage` is handed directly. A store's own `omero` block usually
// records the detector's full range, which opens close to black. This
// patches `fetch` to rewrite a store's zarr metadata document in flight,
// for a `colors` and a `contrast_limits` value set per viewer instance.
// Optional: a model with neither value set never touches `fetch` at all.
const overrides = new Map();
let fetchPatched = false;

const METADATA = /\/(zarr\.json|\.zattrs)$/;

function patchFetchOnce() {
  if (fetchPatched) return;
  fetchPatched = true;
  const realFetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input?.url ?? '';
    const response = await realFetch(input, init);
    if (!METADATA.test(url)) return response;
    let entry;
    for (const [prefix, value] of overrides) {
      if (url.startsWith(prefix)) { entry = value; break; }
    }
    if (!entry) return response;
    try {
      const meta = JSON.parse(await response.clone().text());
      const omero = meta?.attributes?.ome?.omero ?? meta?.omero;
      if (!Array.isArray(omero?.channels)) return response;
      omero.channels.forEach((channel, i) => {
        const color = entry.colors?.[i];
        const limits = entry.contrast_limits?.[i];
        if (color) channel.color = String(color).replace(/^#/, '');
        if (limits) {
          channel.window = { ...channel.window, start: limits[0], end: limits[1] };
        }
      });
      return new Response(JSON.stringify(meta), {
        status: response.status,
        headers: response.headers,
      });
    } catch {
      // A metadata document this cannot parse is one it leaves alone.
      return response;
    }
  };
}

function overrideChannels(source, { colors, contrast_limits: limits }) {
  if (!colors && !limits) return () => {};
  patchFetchOnce();
  overrides.set(source, { colors, contrast_limits: limits });
  return () => overrides.delete(source);
}

export default {
  async render({ model, el }) {
    const vizarr = await import('./vizarr-vendor/dist/index.js');

    const div = document.createElement('div');
    Object.assign(div.style, {
      height: model.get('height') ?? '500px',
      width: '100%',
      backgroundColor: 'black',
    });
    el.appendChild(div);

    const viewer = await vizarr.createViewer(div, {
      menuOpen: model.get('menuOpen') ?? false,
    });

    // Vizarr's own first viewStateChange, right after addImage, reports a
    // `target` that is always the laid-out content's own center -- true for
    // a single image, and also true for a plate, confirmed live against a
    // real 11-well plate by cross-checking that same target two different
    // ways. The content's full extent then falls out of that one point:
    // [target[0] * 2, target[1] * 2], with no need to separately compute a
    // plate's own row/column layout.
    // Zooms out (or in) to fit the whole loaded content -- a single image,
    // or every well of a plate -- inside the canvas's own current size.
    // Needed because vizarr does not do this on its own: its default zoom
    // is computed once at mount time, independent of how large the host
    // actually renders the canvas, so the same content can end up filling
    // only a small corner of a much bigger canvas. Confirmed against a real
    // plate: the content was there and correctly placed the whole time,
    // just small enough on a wide canvas to look like nothing had loaded.
    let contentCenter = null;
    function fitToView() {
      if (!contentCenter) return;
      const canvas = div.querySelector('canvas');
      if (!canvas) return;
      // deck.gl's own zoom is defined in CSS pixels, not the canvas's
      // backing-store size: canvas.width/height are device pixels, twice
      // as large as clientWidth/clientHeight on a 2x display, confirmed
      // live -- using the device-pixel size here under-zoomed by a full
      // level and left the content at half the size it should have been.
      const extentW = contentCenter[0] * 2;
      const extentH = contentCenter[1] * 2;
      const zoomX = Math.log2(canvas.clientWidth / extentW);
      const zoomY = Math.log2(canvas.clientHeight / extentH);
      // A little under a tight fit, so the content does not touch the edges.
      viewer.setViewState({ target: contentCenter, zoom: Math.min(zoomX, zoomY) - 0.15 });
    }
    // Fits automatically the first time, so a scientist never has to find
    // the button on first open: `target` on vizarr's own first
    // viewStateChange, right after addImage, is always the laid-out
    // content's own center -- true for a single image, and also true for a
    // plate, confirmed live against a real 11-well plate by cross-checking
    // that same target two different ways. Calling setViewState back
    // synchronously, inside the handler for the viewStateChange it is
    // reacting to, did not stick, confirmed live: the view stayed at
    // vizarr's own original default every time. A later, separate call
    // (the button) always worked. Queuing this one as a new task, not a
    // microtask, puts it safely after whatever vizarr's own init does next.
    // Tracked on every change, not just the first, so a caller can convert a
    // screen position to this source's own pixel coordinates (a dragged
    // selection box, for the crop-to-PNG export) against whatever the
    // scientist is currently looking at, not just the state at mount time.
    let currentViewState = null;
    viewer.on('viewStateChange', (vs) => {
      currentViewState = vs;
      if (contentCenter) return;
      contentCenter = vs.target;
      setTimeout(fitToView, 0);
    });

    const source = model.get('source');
    const unregister = overrideChannels(source, {
      colors: model.get('colors'),
      contrast_limits: model.get('contrast_limits'),
    });
    viewer.addImage({ source });

    const stopMirroring = mirrorWidgetStyles(el.getRootNode());

    const teardown = () => {
      unregister();
      stopMirroring();
      viewer.destroy?.();
    };
    // Attached to the returned function rather than returning {teardown,
    // fitToView, ...}: anywidget's own contract expects render() to return
    // either nothing or a plain cleanup function, called as one. A real
    // anywidget host (myst-theme) only ever calls this as a function, so
    // the extra properties are invisible to it; app/web/host.js reads them
    // to wire up its own "Fit" button and region-export drag.
    teardown.fitToView = fitToView;
    // (target, zoom), deck.gl's own OrthographicView state, or null before
    // the first viewStateChange fires. zoom's own definition, confirmed live
    // while building fitToView above: screenCssPx = dataPx * 2**zoom, origin
    // at the canvas's own CSS-pixel center.
    teardown.getViewState = () => currentViewState;
    // The colors and contrast limits showing in vizarr's own channel panel
    // right now, including any the scientist dragged since the well opened,
    // as {colors: ["00FF00", ...], contrast_limits: [[800, 4000], ...], timepoint}, in
    // the store's own channel order. Vizarr keeps these in internal state it
    // does not export, so this reads them back off its panel: each channel
    // has a two-thumb slider (the thumbs' aria-valuenow are the limits) whose
    // inline CSS color is the channel color. Null if no channel is found.
    teardown.getChannelSettings = () => {
      const colors = [];
      const contrast_limits = [];
      div.querySelectorAll('.MuiSlider-root').forEach((root) => {
        const thumbs = root.querySelectorAll('[role="slider"]');
        const rgb = /rgb\(\s*(\d+),\s*(\d+),\s*(\d+)\s*\)/.exec(root.style.color || '');
        if (thumbs.length !== 2 || !rgb) return;
        const lo = Number(thumbs[0].getAttribute('aria-valuenow'));
        const hi = Number(thumbs[1].getAttribute('aria-valuenow'));
        if (!Number.isFinite(lo) || !Number.isFinite(hi)) return;
        colors.push(rgb.slice(1, 4).map((v) => Number(v).toString(16).padStart(2, '0')).join('').toUpperCase());
        contrast_limits.push([Math.round(lo), Math.round(hi)]);
      });
      if (!colors.length) return null;
      // The T slider's position, the timepoint the viewer is showing. Found
      // through its "T: 3/8" label, since the panel has no other marker.
      let timepoint = 0;
      const tLabel = [...div.querySelectorAll('*')].find(
        (e) => e.children.length === 0 && /^T:\s*\d+\s*\/\s*\d+$/.test(e.textContent.trim()),
      );
      for (let node = tLabel; node && node !== div; node = node.parentElement) {
        const thumb = node.querySelector('[role="slider"]');
        if (thumb) {
          timepoint = Math.max(0, Math.round(Number(thumb.getAttribute('aria-valuenow')) || 0));
          break;
        }
      }
      return { colors, contrast_limits, timepoint };
    };
    return teardown;
  },
};
