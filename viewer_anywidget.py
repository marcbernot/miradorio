"""
Mirador inside JupyterLab, with its state readable from Python.

    from viewer import mirador
    w = mirador(BSB_URL, (MZK_URL, 5))   # show it (last line of the cell)

    # later, in another cell:
    w.views        # what each window shows: pages + visible region + IIIF URLs
    w.urls         # just the IIIF URLs of the visible regions
    w.state        # Mirador workspace state (restorable)
    w.save("session.json")

    w2 = mirador(state="session.json")   # reopen exactly as it was
    w.restore(other_state)               # or load a state into a live viewer

Needs:  pip install anywidget
Keys:   ←/→ turn pages in the focused window, Shift+←/→ all windows,
        1–9 focus window n.
"""

import json
import pathlib
import urllib.request

import anywidget
import traitlets


def canvas_id(manifest_url, page):
    """page = 1-based position of the image in the manifest"""
    with urllib.request.urlopen(manifest_url) as r:
        m = json.load(r)
    canvases = m.get("items") or m["sequences"][0]["canvases"]  # v3 or v2
    c = canvases[page - 1]
    return c.get("id") or c["@id"]


PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>html,body,#viewer{margin:0;height:100%}</style></head><body>
<div id="viewer"></div>
<script src="https://unpkg.com/mirador@__VERSION__/dist/mirador.min.js"></script>
<script>
const v = Mirador.viewer(__CFG__);
window.miradorInstance = v;   // handy in the browser console
// Mirador 3 groups its API under .actions/.selectors; Mirador 4 also exports it flat.
const A = Mirador.actions || Mirador, S = Mirador.selectors || Mirador;
const INITIAL_STATE = __STATE__;

// ---------- keyboard (unchanged) ----------
// ←/→ turn pages in the focused window; Shift+←/→ turn all windows together.
// ↑/↓ still pan the image.
document.addEventListener('keydown', e => {
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
  if (e.target.closest && e.target.closest('input, textarea, [contenteditable]')) return;
  e.preventDefault(); e.stopPropagation();
  const s = v.store.getState();
  const all = Object.keys(s.windows);
  const ids = e.shiftKey ? all : [s.workspace.focusedWindowId || all[0]];
  const act = e.key === 'ArrowRight' ? A.setNextCanvas : A.setPreviousCanvas;
  ids.forEach(id => v.store.dispatch(act(id)));
}, true);

document.addEventListener('keydown', e => {
  if (!/^[1-9]$/.test(e.key) || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest && e.target.closest('input, textarea, [contenteditable]')) return;
  const ids = Object.keys(v.store.getState().windows);
  const id = ids[Number(e.key) - 1];
  if (id) { e.preventDefault(); v.store.dispatch(A.focusWindow(id)); }
}, true);

// ---------- manifest helpers (IIIF Presentation 2 and 3) ----------
const first = x => (Array.isArray(x) ? x[0] : x);
function text(l) {
  if (l == null) return '';
  if (typeof l === 'string') return l;
  if (Array.isArray(l)) return text(l[0]);
  if (l['@value'] != null) return l['@value'];
  const vals = Object.values(l)[0];
  return Array.isArray(vals) ? String(vals[0]) : String(vals ?? '');
}
const canvasesOf = m => m.items || (m.sequences && m.sequences[0] && m.sequences[0].canvases) || [];
function imageOf(c) {
  let body;
  if (c.items) {                                   // v3
    const annos = (c.items[0] && c.items[0].items) || [];
    const a = annos.find(x => x.motivation === 'painting') || annos[0];
    body = a && first(a.body);
  } else if (c.images && c.images[0]) {            // v2
    body = c.images[0].resource;
  }
  if (body && (body.type === 'Choice' || body['@type'] === 'oa:Choice')) {
    body = body.default || first(body.items);
  }
  if (!body) return null;
  const svc = first(body.service);
  let sid = svc && (svc.id || svc['@id']);
  if (sid) sid = sid.replace(/\/info\.json$/, '').replace(/\/$/, '');
  const kind = svc ? `${svc.type || svc['@type'] || ''} ${svc['@context'] || ''} ${svc.profile || ''}` : '';
  return {
    url: body.id || body['@id'],
    width: body.width, height: body.height,
    service: sid || null,
    v3: /ImageService3|image\/3/.test(kind),
  };
}

// Same layout rule as Mirador's CanvasWorld (3.x and 4.x): in book view, canvases are
// scaled to a common height (or width, for vertical viewing directions).
function layout(cs, dir) {
  const dx = dir === 'right-to-left' ? -1 : (/top|bottom/.test(dir || '') ? 0 : 1);
  const dy = dir === 'top-to-bottom' ? 1 : dir === 'bottom-to-top' ? -1 : 0;
  const scale = dy === 0 ? Math.min(...cs.map(c => c.height)) : Math.min(...cs.map(c => c.width));
  let ix = 0, iy = 0;
  const out = cs.map(c => {
    const ar = c.width / c.height;
    let w = 0, h = 0;
    if (!isNaN(ar)) {
      if (dy === 0) { h = scale; w = Math.floor(scale * ar); }
      else          { w = scale; h = Math.floor(scale / ar); }
    }
    const o = { c, x: ix, y: iy, w, h };
    ix += dx * w; iy += dy * h;
    return o;
  });
  const W = dx === 0 ? scale : Math.abs(ix), H = dy === 0 ? scale : Math.abs(iy);
  return out.map(o => ({ ...o, x: dx === -1 ? o.x + W - o.w : o.x, y: dy === -1 ? o.y + H - o.h : o.y }));
}

// Real image size from the info.json responses Mirador keeps in its store.
function infoSize(s, service) {
  const norm = u => String(u).replace(/\/info\.json$/, '').replace(/\/$/, '');
  for (const [k, v] of Object.entries(s.infoResponses || {})) {
    const j = v && v.json;
    if (j && (norm(k) === service || norm(j.id || j['@id'] || '') === service)) return [j.width, j.height];
  }
  return null;
}

// The OpenSeadragon image drawn for a canvas (its centre lies inside the canvas).
function osdItemFor(osdViewer, o) {
  if (!osdViewer || !osdViewer.world) return null;
  for (let i = 0; i < osdViewer.world.getItemCount(); i++) {
    const it = osdViewer.world.getItemAt(i);
    if (!it || !it.source || !it.source.dimensions) continue;
    const b = it.getBounds(true), mx = b.x + b.width / 2, my = b.y + b.height / 2;
    if (mx >= o.x && mx <= o.x + o.w && my >= o.y && my <= o.y + o.h) return it;
  }
  return null;
}

// ---------- describe what each window shows ----------
function describe() {
  const s = v.store.getState();
  const focused = s.workspace.focusedWindowId;
  return Object.keys(s.windows).map((id, wi) => {
    const win = s.windows[id];
    const m = (s.manifests[win.manifestId] || {}).json;
    const out = {
      window: wi + 1, window_id: id, focused: id === focused,
      manifest: win.manifestId, manifest_label: m ? text(m.label) : '',
      view: win.view, canvases: [],
    };
    if (!m) return out;

    const all = canvasesOf(m);
    const visible = win.visibleCanvases || (win.canvasId ? [win.canvasId] : []);
    const cs = [];
    all.forEach((c, i) => {
      const cid = c.id || c['@id'];
      if (visible.includes(cid)) cs.push({ id: cid, index: i + 1, label: text(c.label),
                                           width: c.width, height: c.height, img: imageOf(c) });
    });
    if (!cs.length) return out;

    const world = layout(cs, m.viewingDirection);
    const vp = s.viewers[id];
    out.zoom = vp ? vp.zoom : null;
    out.rotation = vp ? (vp.rotation || 0) : 0;
    out.flip = vp ? !!vp.flip : false;

    // Visible part of the world, in world units (= canvas units in single view).
    let box = null;
    // Best: ask OpenSeadragon itself (Mirador 4 exports OSDReferences).
    const ref = Mirador.OSDReferences && Mirador.OSDReferences.get(id);
    const osdViewer = ref && ref.current;
    if (osdViewer && osdViewer.viewport && osdViewer.world && osdViewer.world.getItemCount() > 0) {
      const b = osdViewer.viewport.getBounds(false);  // target bounds (not mid-animation), rotation included
      box = { x: b.x, y: b.y, w: b.width, h: b.height };
      out.measured = 'openseadragon';
    } else if (vp && vp.zoom) {
      // Fallback (Mirador 3): rebuild the bounds from zoom + the viewer's size on screen.
      const el = document.getElementById(id);
      const osd = el && [...el.querySelectorAll('.openseadragon-container')]
        .sort((a, b) => b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight)[0];
      if (osd && osd.clientWidth && osd.clientHeight) {
        let w = 1 / vp.zoom, h = w * osd.clientHeight / osd.clientWidth;
        if (out.rotation % 180 !== 0) [w, h] = [h, w];
        box = { x: vp.x - w / 2, y: vp.y - h / 2, w, h };
        out.measured = 'screen size';
      }
    }

    for (const o of world) {
      const c = o.c;
      const rec = { index: c.index, id: c.id, label: c.label, canvas_size: [c.width, c.height] };
      let x0 = o.x, y0 = o.y, x1 = o.x + o.w, y1 = o.y + o.h;   // whole canvas by default
      if (box) {
        x0 = Math.max(x0, box.x); y0 = Math.max(y0, box.y);
        x1 = Math.min(x1, box.x + box.w); y1 = Math.min(y1, box.y + box.h);
      }
      if (!(o.w > 0 && o.h > 0) || x1 <= x0 || y1 <= y0) { rec.visible = false; out.canvases.push(rec); continue; }
      rec.visible = true;
      const sx = c.width / o.w, sy = c.height / o.h;
      const cx = Math.round((x0 - o.x) * sx), cy = Math.round((y0 - o.y) * sy);
      const cw = Math.round((x1 - x0) * sx), ch = Math.round((y1 - y0) * sy);
      rec.region = [cx, cy, cw, ch];                      // canvas coordinates
      rec.whole_page = cx <= 1 && cy <= 1 && cw >= c.width - 2 && ch >= c.height - 2;
      rec.canvas_fragment = `${c.id}#xywh=${cx},${cy},${cw},${ch}`;

      const img = c.img;
      if (img) {
        rec.image = img.url;
        // Where the image really sits: if the image's shape differs from the canvas
        // (e.g. MZK's 1000x1000 placeholder canvases), OpenSeadragon shrinks it to fit
        // and centres it, so canvas coordinates are NOT image pixels.
        let r = null;
        const item = osdItemFor(osdViewer, o);
        const view = box || { x: o.x, y: o.y, w: o.w, h: o.h };
        if (item) {                                    // exact: ask OpenSeadragon
          const ib = item.getBounds(true), d = item.source.dimensions;
          rec.image_size = [Math.round(d.x), Math.round(d.y)];
          const ax0 = Math.max(ib.x, view.x), ay0 = Math.max(ib.y, view.y);
          const ax1 = Math.min(ib.x + ib.width, view.x + view.w), ay1 = Math.min(ib.y + ib.height, view.y + view.h);
          if (ax1 > ax0 && ay1 > ay0) {
            const p0 = item.viewportToImageCoordinates(ax0, ay0, true);
            const p1 = item.viewportToImageCoordinates(ax1, ay1, true);
            const X0 = Math.max(0, Math.round(p0.x)), Y0 = Math.max(0, Math.round(p0.y));
            const X1 = Math.min(d.x, Math.round(p1.x)), Y1 = Math.min(d.y, Math.round(p1.y));
            r = [X0, Y0, X1 - X0, Y1 - Y0];
          }
        } else {                                       // fallback: same fit-and-centre rule
          const info = img.service && infoSize(s, img.service);
          const iw = (info && info[0]) || img.width || c.width;
          const ih = (info && info[1]) || img.height || c.height;
          if (info || (img.width && img.height)) rec.image_size = [iw, ih];
          const k = Math.min(o.w / iw, o.h / ih);     // world units per image pixel
          const px = o.x + (o.w - iw * k) / 2, py = o.y + (o.h - ih * k) / 2;
          const ax0 = Math.max(px, view.x), ay0 = Math.max(py, view.y);
          const ax1 = Math.min(px + iw * k, view.x + view.w), ay1 = Math.min(py + ih * k, view.y + view.h);
          if (ax1 > ax0 && ay1 > ay0) {
            r = [Math.round((ax0 - px) / k), Math.round((ay0 - py) / k),
                 Math.round((ax1 - ax0) / k), Math.round((ay1 - ay0) / k)];
          }
        }
        if (!r || r[2] <= 0 || r[3] <= 0) {            // looking at blank canvas, not the image
          rec.image_region = null; rec.iiif_url = null;
          out.canvases.push(rec); continue;
        }
        rec.image_region = r;
        if (img.service) {
          const size = img.v3 ? 'max' : 'full';
          const rot = `${out.flip ? '!' : ''}${out.rotation}`;
          rec.image_service = img.service;
          rec.iiif_url = `${img.service}/${r.join(',')}/${size}/${rot}/default.jpg`;
          rec.iiif_full_url = `${img.service}/full/${size}/${rot}/default.jpg`;
        } else {
          rec.iiif_url = null;   // plain image, no IIIF Image API: crop it yourself
        }
      }
      out.canvases.push(rec);
    }
    return out;
  });
}

// ---------- talk to Python (via the anywidget wrapper in the parent page) ----------
function exportable() {
  const st = JSON.parse(JSON.stringify(S.getExportableState(v.store.getState())));
  delete st.config;   // large and constant; re-added on import
  return st;
}
let timer = null;
function post() {
  clearTimeout(timer);
  timer = setTimeout(() => {
    try {
      parent.postMessage({ source: 'mirador-jupyter', state: exportable(), views: describe() }, '*');
    } catch (err) { console.error('mirador-jupyter:', err); }
  }, 300);
}
function importState(st) {
  const full = { ...st, config: st.config || v.store.getState().config };
  v.store.dispatch(A.importMiradorState(full));
  reapplyViewports(st.viewers || {});
}

// After an import, Mirador/OpenSeadragon fit each page to the window as soon as its
// image loads, overwriting the restored zoom. Wait for that, then put the saved
// viewport back (a few attempts at most, so we never fight the user).
function reapplyViewports(saved) {
  Object.entries(saved).forEach(([id, want]) => {
    if (!want || !want.zoom) return;
    let polls = 0, applied = 0, readySince = null;
    const close = cur => cur && Math.abs(cur.zoom - want.zoom) <= want.zoom * 0.01
      && Math.abs(cur.x - want.x) <= 0.01 / want.zoom && Math.abs(cur.y - want.y) <= 0.01 / want.zoom;
    const tick = () => {
      if (++polls > 150) return;                           // give up after ~30 s
      const s = v.store.getState();
      if (!s.windows[id]) return;                          // window was closed
      const ref = Mirador.OSDReferences && Mirador.OSDReferences.get(id);
      const osd = ref && ref.current;
      const ready = osd ? osd.world && osd.world.getItemCount() > 0 : !!s.viewers[id];
      if (!ready) { setTimeout(tick, 200); return; }
      if (readySince === null) { readySince = polls; setTimeout(tick, 700); return; }  // let the auto-fit happen first
      const cur = osd
        ? { x: osd.viewport.centerSpringX.target.value, y: osd.viewport.centerSpringY.target.value,
            zoom: osd.viewport.zoomSpring.target.value }
        : s.viewers[id];
      if (close(cur) || applied >= 3) return;
      applied += 1;
      if (osd) {
        // Mirador 4 animates pan+zoom together and drifts; set OpenSeadragon directly.
        const vp = osd.viewport, P = vp.getCenter().constructor;
        vp.zoomTo(want.zoom, null, true);
        vp.panTo(new P(want.x, want.y), true);
        if (want.rotation != null) vp.setRotation(want.rotation);
        if (want.flip != null) vp.setFlip(!!want.flip);
      }
      v.store.dispatch(A.updateViewport(id, {      // keep Mirador's store in step
        x: want.x, y: want.y, zoom: want.zoom, rotation: want.rotation || 0, flip: !!want.flip,
      }));
      setTimeout(tick, 900);                               // check that it stuck
    };
    setTimeout(tick, 200);
  });
}
window.addEventListener('message', e => {
  const d = e.data;
  if (!d || d.source !== 'jupyter-mirador') return;
  if (d.cmd === 'import' && d.state) importState(d.state);
  if (d.cmd === 'refresh') post();
});
v.store.subscribe(post);
new ResizeObserver(post).observe(document.body);
if (INITIAL_STATE) importState(INITIAL_STATE);
post();
</script></body></html>"""


_ESM = r"""
function render({ model, el }) {
  const iframe = document.createElement('iframe');
  iframe.setAttribute('allowfullscreen', '');
  iframe.style.cssText = `width:100%;height:${model.get('height')};border:0`;
  iframe.srcdoc = model.get('_page');
  el.appendChild(iframe);

  const onMessage = e => {
    const d = e.data;
    if (e.source !== iframe.contentWindow || !d || d.source !== 'mirador-jupyter') return;
    model.set('state', d.state);
    model.set('views', d.views);
    model.save_changes();
  };
  const onCustom = msg => {
    if (iframe.contentWindow) iframe.contentWindow.postMessage({ source: 'jupyter-mirador', ...msg }, '*');
  };
  window.addEventListener('message', onMessage);
  model.on('msg:custom', onCustom);
  return () => {
    window.removeEventListener('message', onMessage);
    model.off('msg:custom', onCustom);
  };
}
export default { render };
"""


class MiradorWidget(anywidget.AnyWidget):
    _esm = _ESM
    _page = traitlets.Unicode("").tag(sync=True)
    height = traitlets.Unicode("85vh").tag(sync=True)
    state = traitlets.Dict({}).tag(sync=True)   # updated by the viewer
    views = traitlets.List([]).tag(sync=True)   # updated by the viewer

    @property
    def urls(self):
        """IIIF Image API URLs of the visible regions (plain image URL if no service)."""
        return [c.get("iiif_url") or c.get("image")
                for w in self.views for c in w["canvases"] if c.get("visible")]

    def save(self, path):
        """Write the restorable Mirador state plus the current views to a JSON file."""
        pathlib.Path(path).write_text(
            json.dumps({"mirador_state": self.state, "views": self.views},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    def restore(self, state):
        """Load a state (dict, saved file path, or Mirador's own 'Export workspace' JSON)."""
        self.send({"cmd": "import", "state": _load_state(state)})

    def refresh(self):
        """Ask the viewer to report its state again (e.g. after resizing)."""
        self.send({"cmd": "refresh"})


def _load_state(state):
    if isinstance(state, (str, pathlib.Path)):
        state = json.loads(pathlib.Path(state).read_text(encoding="utf-8"))
    return state.get("mirador_state", state)


def _js(obj):
    """JSON that is safe to put inside a <script> element."""
    return json.dumps(obj).replace("</", "<\\/")


def mirador(*items, height="85vh", state=None, version="4.3.0"):
    """items: manifest URLs, or (url, page) tuples to open at a given image.
    state: a saved state (dict or JSON file) to reopen instead of items.
    version: Mirador version from unpkg. 4.x is recommended: 3.4.3 opens pages
             that have a plain image (no IIIF image service) at the wrong zoom."""
    windows = []
    for it in items:
        url, page = (it, None) if isinstance(it, str) else it
        w = {"manifestId": url, "view": "single"}
        if page:
            w["canvasId"] = canvas_id(url, page)
        windows.append(w)
    cfg = {"id": "viewer",
           "workspace": {"type": "mosaic"},
           "window": {"defaultView": "single"},
           "windows": [] if state is not None else windows}
    init = _load_state(state) if state is not None else None
    page = (PAGE.replace("__VERSION__", version)
                .replace("__CFG__", _js(cfg)).replace("__STATE__", _js(init)))
    return MiradorWidget(_page=page, height=height)
