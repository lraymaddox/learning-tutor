// Paper to Lesson: single-page client. All model-written text is inserted as
// text nodes (never innerHTML), so lesson content cannot inject markup.
const view = document.getElementById('view');
const SVG = 'http://www.w3.org/2000/svg';
let cleanup = null;

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
  return el;
}
function s(tag, attrs) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  return el;
}
async function api(path, opts = {}) {
  if (opts.json) { opts.body = JSON.stringify(opts.json); opts.headers = { 'Content-Type': 'application/json' }; }
  const r = await fetch('/api' + path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Request failed (' + r.status + ')');
  return data;
}
const fmt = (t) => Math.floor(t / 60) + ':' + String(Math.floor(t % 60)).padStart(2, '0');
const msg = (text, ok) => h('div', { class: 'msg' + (ok ? ' ok' : ''), role: 'status' }, text);
const billingLabels = { payg: 'Pay as you go', m_plan: 'M Plan quota or Credits' };
const routeLabel = (cfg) => [PROVIDER_LABELS[cfg.provider], cfg.model,
  billingLabels[cfg.billing] || 'Developer API billing'].join(' · ');

function transcriber(cfg, mode, input, setText) {
  const note = h('div');
  let request;
  const button = h('button', { disabled: true, onclick: async () => {
    const file = input();
    if (!cfg || !file) return;
    const fd = new FormData();
    fd.append('file', file, file.name || 'question');
    fd.append('mode', mode);
    fd.append('provider', cfg.provider);
    if (cfg.billing) fd.append('billing', cfg.billing);
    const current = new AbortController();
    request = current;
    refresh(); note.replaceChildren(msg('Transcribing…', true));
    try {
      const { text } = await api('/transcribe', { method: 'POST', body: fd, signal: current.signal });
      if (request === current) { setText(text); note.replaceChildren(msg('Transcript ready. Review and edit it before using it.', true)); }
    } catch (e) { if (request === current) note.replaceChildren(msg(e.message)); }
    finally { if (request === current) { request = null; refresh(); } }
  } }, 'Transcribe');
  function refresh() { button.disabled = !cfg || !input() || !!request; }
  function clear() { request?.abort(); request = null; note.replaceChildren(); refresh(); }
  return {
    el: h('div', { class: 'media-controls' },
      h('div', { class: 'muted' }, cfg
        ? `${routeLabel(cfg)}. Transcribe sends this audio to the provider; its retention terms apply.`
        : h('a', { href: '#/models' }, 'Choose a transcription provider and billing in Models.')),
      h('div', { class: 'row' }, button), note),
    refresh, clear,
  };
}

function recordQuestion(cfg, setText) {
  let recorder, stream, timer, audio, disposed = false;
  const status = h('div', { class: 'muted', role: 'status' });
  const box = transcriber(cfg, 'recording', () => audio, (text) => {
    audio = null; status.textContent = ''; sync(); setText(text);
  });
  const record = h('button', { onclick: async () => {
    audio = null; box.clear(); sync();
    record.disabled = true;
    try {
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw new Error();
      const input = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (disposed) { input.getTracks().forEach((track) => track.stop()); return; }
      stream = input;
      const capture = new MediaRecorder(stream);
      const chunks = [];
      capture.ondataavailable = ({ data }) => { if (data.size) chunks.push(data); };
      capture.onstop = () => {
        if (recorder !== capture) return;
        release();
        audio = new Blob(chunks, { type: capture.mimeType });
        status.textContent = audio.size ? 'Recording ready. Transcribe or discard it.' : 'No audio was recorded.';
        if (!audio.size) audio = null;
        sync();
      };
      capture.onerror = () => {
        release(); status.textContent = 'Recording failed. You can still type your question.'; sync();
      };
      capture.start();
      recorder = capture;
      timer = setTimeout(() => { if (capture.state === 'recording') capture.stop(); }, 59000);
      status.textContent = 'Recording… Up to 60 seconds.'; sync();
    } catch {
      release(); sync();
      status.textContent = 'Microphone access is unavailable. You can still type your question.';
    }
  } }, 'Record question');
  const stop = h('button', { onclick: () => { if (recorder?.state === 'recording') recorder.stop(); } }, 'Stop recording');
  const clear = h('button', { onclick: () => { release(); audio = null; status.textContent = ''; box.clear(); sync(); } }, 'Discard recording');
  function release() {
    clearTimeout(timer);
    const capture = recorder;
    recorder = null;
    if (capture?.state === 'recording') capture.stop();
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
  }
  function sync() {
    record.disabled = !cfg || !!recorder;
    stop.disabled = !recorder;
    clear.disabled = !recorder && !audio;
    box.refresh();
  }
  sync();
  return {
    el: h('div', { class: 'media-controls' }, h('div', { class: 'row' }, record, stop, clear), status, box.el),
    dispose() { disposed = true; release(); audio = null; box.clear(); },
  };
}

function lessonClip(L, audio, currentSection, cfg) {
  const path = `/lessons/${L.id}/clip`;
  const content = h('div', { class: 'media-controls' });
  const panel = h('details', { class: 'card clip-panel' }, h('summary', {}, 'Optional video clip'), content);
  const video = h('video', { controls: true, preload: 'metadata', playsInline: true,
    'aria-label': 'Generated lesson clip', onplay: () => audio.pause() });
  let job, timer, stopped = false, busy = false, problem = '';
  const pending = () => ['submitting', 'processing'].includes(job?.status);
  function render() {
    if (stopped || !panel.open) return;
    if (job?.status === 'ready') {
      if (!video.src) video.src = '/api' + path + '/video';
      if (!content.contains(video)) content.replaceChildren(
        h('div', { class: 'muted' }, `AI-generated clip · ${L.sections[job.section].title}`), video);
      return;
    }
    const available = job && ['not_requested', 'failed'].includes(job.status);
    const section = currentSection();
    const button = available && cfg ? h('button', { class: 'primary', disabled: busy, onclick: async () => {
      busy = true; problem = ''; render();
      try {
        await api(path, { method: 'POST', json: { ...cfg, section, retry: job.status === 'failed' } });
        job = { status: 'submitting', routing: cfg, section };
      } catch (e) { problem = e.message; }
      finally { busy = false; render(); if (pending()) refresh(); }
    } }, job.status === 'failed' ? 'Retry clip for selected section' : 'Generate clip for selected section') : null;
    const route = pending() ? job.routing : cfg;
    content.replaceChildren(...[
      route ? h('div', { class: 'muted' }, `${routeLabel(route)}. Six seconds, 768p. The section title and narration go to MiniMax.`) : null,
      pending() ? msg(`Generating a clip for ${L.sections[job.section].title}. Lesson playback is still available.`, true) : null,
      job?.error ? msg(job.error) : null, problem ? msg(problem) : null,
      available && cfg ? h('div', {}, 'Selected section: ', L.sections[section].title) : null,
      available && !cfg ? h('a', { href: '#/models' }, 'Choose MiniMax video and pay-as-you-go billing in Models.') : null,
      button].filter(Boolean));
  }
  async function refresh() {
    clearTimeout(timer);
    try { job = await api(path); problem = ''; render(); }
    catch (e) { problem = e.message; render(); }
    if (!stopped && panel.open && pending()) timer = setTimeout(refresh, 2500);
  }
  panel.ontoggle = () => { if (panel.open) refresh(); else { clearTimeout(timer); video.pause(); } };
  return { panel, render, pause: () => video.pause(), dispose() {
    stopped = true; clearTimeout(timer); video.pause(); video.removeAttribute('src'); video.load();
  } };
}

function uploadTranscript(cfg, forLesson) {
  const input = h('input', { type: 'file', accept: '.mp3,.wav,.m4a,.ogg' });
  const text = h('textarea', { rows: 5, spellcheck: false, disabled: true });
  const exports = h('div', { class: 'row' });
  const copyNote = h('div');
  const transcription = transcriber(cfg, 'upload', () => input.files[0], (value) => {
    text.value = value; text.disabled = false; exports.hidden = false; text.focus();
  });
  input.onchange = () => { text.value = ''; text.disabled = true; exports.hidden = true; copyNote.replaceChildren(); transcription.clear(); };
  const download = h('button', { onclick: () => {
    if (!text.value.trim()) return;
    const url = URL.createObjectURL(new Blob([text.value], { type: 'text/plain;charset=utf-8' }));
    h('a', { href: url, download: 'transcript.txt' }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } }, 'Download .txt');
  if (!forLesson) exports.append(h('button', { onclick: async () => {
    try { await navigator.clipboard.writeText(text.value); copyNote.replaceChildren(msg('Transcript copied.', true)); }
    catch { text.select(); copyNote.replaceChildren(msg('Copy the selected text with your keyboard.')); }
  } }, 'Copy'), download);
  exports.hidden = true;
  return {
    el: h('div', { class: 'media-controls' }, h('label', {}, 'Upload audio (MP3, WAV, M4A, Ogg)', input),
      h('p', { class: 'muted' }, 'Up to 8 minutes and 25 MiB. Raw audio is not stored with a lesson.'), transcription.el,
      h('label', {}, forLesson ? 'Review transcript for lesson source' : 'Editable transcript', text), exports, copyNote),
    text, dispose: transcription.clear,
  };
}

// ------------------------------------------------------------------ home
async function home() {
  const initialHash = location.hash;
  const note = h('div');
  const file = h('input', { type: 'file', accept: 'application/pdf' });
  const url = h('input', { type: 'url', placeholder: 'https://arxiv.org/abs/…' });
  const sel = (opts) => h('select', {}, opts.map(([v, t, d]) => h('option', { value: v, selected: d }, t)));
  const S = await api('/settings');
  if (location.hash !== initialHash) return;
  if (location.hash === '#/transcribe') {
    const standalone = uploadTranscript(S.components.transcription, false);
    view.replaceChildren(h('div', { class: 'narrow' }, h('h1', {}, 'Transcribe an audio file'),
      h('div', { class: 'card' }, h('div', { class: 'muted' }, 'No lesson or transcript history is created.'), standalone.el)));
    cleanup = standalone.dispose;
    return;
  }
  const audioSource = uploadTranscript(S.components.transcription, true);
  const source = sel([['pdf', 'Research paper (PDF)'], ['audio', 'Audio recording']]);
  const pdfFields = h('div', {}, h('div', { class: 'grid' },
    h('label', {}, 'Upload a PDF', file), h('label', {}, 'Or paste a link (arXiv or direct PDF)', url)));
  audioSource.el.hidden = true;
  source.onchange = () => {
    const wantsAudio = source.value === 'audio';
    pdfFields.hidden = wantsAudio; audioSource.el.hidden = !wantsAudio;
    if (!wantsAudio) audioSource.dispose();
  };
  const illustration = S.components.illustration;
  const audience = sel([['beginner', 'Curious beginner'], ['undergrad', 'Undergraduate in the field', true],
    ['researcher', 'Researcher in another field'], ['expert', 'Expert, just the contributions']]);
  const length = sel([['short', 'Short overview (about 5 min)'], ['standard', 'Standard (about 15 min)', true],
    ['deep', 'Deep dive (about 30 min)']]);
  const board = sel([['white', 'Whiteboard', true], ['chalk', 'Chalkboard']]);
  const review = h('input', { type: 'checkbox', checked: true });
  const generate = h('input', { type: 'checkbox', 'aria-describedby': 'image-generation-note' });
  const go = h('button', { class: 'primary', onclick: async () => {
    const fd = new FormData();
    if (source.value === 'audio') {
      if (audioSource.text.disabled || !audioSource.text.value.trim()) {
        note.replaceChildren(msg('Transcribe the audio and review the text first.')); return;
      }
      fd.append('transcript', audioSource.text.value);
    } else {
      if (file.files[0]) fd.append('file', file.files[0]);
      fd.append('url', url.value);
    }
    fd.append('audience', audience.value); fd.append('length', length.value);
    fd.append('board_style', board.value); fd.append('review', review.checked); fd.append('generate_images', generate.checked);
    if (generate.checked) {
      fd.append('illustration_provider', illustration.provider);
      fd.append('illustration_billing', illustration.billing || '');
    }
    go.disabled = true; note.replaceChildren(msg(source.value === 'audio' ? 'Preparing your transcript lesson…' : 'Reading the PDF…', true));
    try { const r = await api('/lessons', { method: 'POST', body: fd }); location.hash = '#/lesson/' + r.id; }
    catch (e) { note.replaceChildren(msg(e.message)); go.disabled = false; }
  } }, 'Generate lesson');
  const list = h('div', { class: 'list' });
  view.replaceChildren(h('div', { class: 'narrow' },
    h('h1', {}, 'Turn a paper or recording into a lesson'),
    h('div', { class: 'card sample-card' },
      h('div', {}, h('div', { class: 'eyebrow' }, 'Sample lesson'), h('h2', {}, 'How a rain garden slows runoff'),
        h('div', { class: 'muted' }, 'Hear the narration and watch the whiteboard and illustrations. No API keys needed.')),
      h('a', { class: 'sample-link', href: '#/sample' }, 'Open sample lesson')),
    h('div', { class: 'card' },
      h('h2', {}, 'Lesson source'),
      h('label', {}, 'Source type', source), pdfFields, audioSource.el,
      h('h2', {}, 'The lesson'),
      h('div', { class: 'grid' }, h('label', {}, 'Who is it for', audience), h('label', {}, 'Lesson length', length), h('label', {}, 'Board', board)),
      h('div', {}, h('label', { class: 'check' }, review, 'Let me review the plan before audio is made'),
        h('label', { class: 'check' }, generate, 'Generate AI illustrations'),
        h('div', { class: 'muted', id: 'image-generation-note' },
          `Optional. ${routeLabel(illustration)}. Sends an illustration description and may incur charges. PDF figures do not require this setting.`)),
      note, h('div', { class: 'row' }, go, h('a', { href: '#/models' }, 'Choose which model runs each step'))),
    h('div', { class: 'card' }, h('h2', {}, 'Your lessons'), list)));
  async function refresh() {
    const rows = await api('/lessons');
    list.replaceChildren(...(rows.length ? rows.map((r) => h('div', { class: 'item' },
      h('a', { class: 'grow', href: '#/lesson/' + r.id }, r.title || 'Untitled'),
      h('span', { class: 'badge ' + r.status }, r.status === 'ready' ? 'Ready' : r.status === 'failed' ? 'Failed' : r.step || 'Queued'),
      h('button', { class: 'quiet', 'aria-label': 'Delete lesson ' + r.title, onclick: async () => {
        if (confirm('Delete "' + r.title + '" and its local media? This cannot be undone.')) { await api('/lessons/' + r.id, { method: 'DELETE' }); refresh(); }
      } }, 'Delete'))) : [h('div', { class: 'muted' }, 'No lessons yet.')]));
  }
  refresh().catch((e) => list.replaceChildren(msg(e.message)));
  const timer = setInterval(() => refresh().catch(() => {}), 4000);
  cleanup = () => { clearInterval(timer); audioSource.dispose(); };
}

// ------------------------------------------------------------------ lesson (status router)
async function lesson(id, sub) {
  const initialHash = location.hash;
  let L;
  try { L = await api('/lessons/' + id); } catch (e) { view.replaceChildren(h('div', { class: 'narrow' }, msg(e.message))); return; }
  if (location.hash !== initialHash) return;
  if (L.status === 'ready') {
    if (sub === 'report') return report(L);
    const overview = '#/lesson/' + id;
    const chapter = chapterIndex(sub, L.sections.length);
    if (chapter < 0) return lessonOverview(L, overview);
    const settings = await api('/settings').catch(() => ({ components: {} }));
    if (location.hash === initialHash) player(L, overview, chapter, null, settings.components);
    return;
  }
  if (L.status === 'awaiting_review') return planReview(L);
  const box = h('div', { class: 'card' });
  view.replaceChildren(h('div', { class: 'narrow' }, h('h1', {}, L.title || 'New lesson'), box));
  if (L.status === 'failed') {
    const retryNote = h('div');
    const retry = (current) => async ({ currentTarget: button }) => {
      if (current && !confirm('Resume unfinished steps using the current Models settings and connected accounts? Their usage or charges apply.')) return;
      button.disabled = true;
      try {
        await api('/lessons/' + id + '/retry' + (current ? '?use_current_models=true' : ''), { method: 'POST' });
        route();
      } catch (e) {
        retryNote.replaceChildren(msg(e.message));
        button.disabled = false;
      }
    };
    box.append(msg('Generation stopped: ' + L.error),
      h('div', { class: 'muted' }, 'Finished steps are kept. Retry uses this lesson’s saved model selections when available.'),
      retryNote,
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: retry(false) }, 'Retry'),
        h('button', { onclick: retry(true) }, 'Retry with current Models settings'),
        h('a', { href: '#/models' }, 'Check model settings')));
    return;
  }
  box.append(h('div', { class: 'eyebrow' }, 'Generating'), h('h2', { role: 'status' }, L.step || 'Queued'),
    h('div', { class: 'muted' }, 'You can leave this page. Generation continues on the server and resumes after a restart.'));
  const timer = setTimeout(route, 2500);
  cleanup = () => clearTimeout(timer);
}

const SAMPLE_ROOT = '/static/sample';
async function sampleLesson(sub) {
  const initialHash = location.hash, overview = '#/sample';
  const response = await fetch(`${SAMPLE_ROOT}/lesson.json`);
  if (!response.ok) throw new Error('The sample lesson could not be loaded.');
  const sample = await response.json();
  if (location.hash !== initialHash) return;
  const chapter = chapterIndex(sub, sample.sections.length);
  if (chapter < 0) lessonOverview(sample, overview);
  else player(sample, overview, chapter, SAMPLE_ROOT);
}

function chapterIndex(route, count) {
  const chapter = /^chapter-([1-9]\d*)$/.exec(route)?.[1];
  return chapter && Number(chapter) <= count ? Number(chapter) - 1 : -1;
}

function chapterTimeline(sections) {
  let total = 0;
  const offsets = sections.map(({ audio }) => {
    const start = total;
    total += audio.duration;
    return start;
  });
  return { offsets, total };
}

function chapterPosition(offsets, total, time) {
  time = Math.max(0, Math.min(total, time));
  const index = offsets.findLastIndex((start) => start <= time);
  return { index, local: time - offsets[index] };
}

function chapterEnding(index, count, quizDue) {
  const hasNext = index + 1 < count;
  if (quizDue && (index !== 0 || !hasNext)) return 'quiz';
  return hasNext ? 'advance' : 'stop';
}

function lessonOverview(L, overview) {
  const { offsets, total } = chapterTimeline(L.sections);
  const count = L.sections.length;
  view.replaceChildren(h('div', { class: 'narrow' },
    h('h1', {}, L.title || 'Lesson overview'),
    h('div', { class: 'card' }, h('h2', {}, 'Learning objectives'),
      h('ul', {}, L.plan.objectives.map((objective) => h('li', {}, objective)))),
    h('div', { class: 'card' }, h('h2', {}, 'Choose a chapter'),
      h('div', { class: 'muted' }, `${count} ${count === 1 ? 'chapter' : 'chapters'} · ${fmt(total)} total`),
      h('ol', { class: 'chapter-list' }, L.sections.map((section, index) => h('li', {},
        h('a', { href: `${overview}/chapter-${index + 1}` },
          h('span', {}, `${index + 1}. ${section.title}`), h('span', { class: 't' }, fmt(offsets[index])))))))));
}

function planReview(L) {
  const note = h('div');
  const objs = L.plan.objectives.map((o) => h('input', { type: 'text', value: o, 'aria-label': 'Objective' }));
  const secs = L.plan.sections.map((sec) => ({ sec, title: h('input', { type: 'text', value: sec.title }), goal: h('textarea', { rows: 2, value: sec.goal }) }));
  view.replaceChildren(h('div', { class: 'narrow' },
    h('h1', {}, 'Review the lesson plan'), h('div', { class: 'muted' }, L.title),
    h('div', { class: 'card' }, h('h2', {}, 'The learner will be able to'), objs),
    h('div', { class: 'card' }, h('h2', {}, 'Sections'),
      secs.map((x, i) => h('div', { class: 'grid' }, h('label', {}, 'Section ' + (i + 1) + ' title', x.title), h('label', {}, 'What it should achieve', x.goal)))),
    note,
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: async (ev) => {
      ev.target.disabled = true;
      try {
        await api('/lessons/' + L.id + '/approve', { method: 'POST', json: {
          objectives: objs.map((o) => o.value.trim()),
          sections: secs.map((x) => ({ ...x.sec, title: x.title.value.trim(), goal: x.goal.value.trim() })) } });
        route();
      } catch (e) { note.replaceChildren(msg(e.message)); ev.target.disabled = false; }
    } }, 'Approve and make the lesson'))));
}

// ------------------------------------------------------------------ board rendering
const INK = { chalk: { ink: '#F4F1E8', hi: '#F6D365', cool: '#9CCBFF' }, white: { ink: '#1B2430', hi: '#B4470F', cool: '#1D4ED8' } };

function drawElement(el, theme) {
  const color = INK[theme][el.color] || INK[theme].ink;
  const stroke = { fill: 'none', stroke: color, 'stroke-width': el.w || 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', pathLength: 1, 'stroke-dasharray': 1 };
  if (el.t === 'text') { const t = s('text', { x: el.x, y: el.y, 'font-size': el.size || 24, fill: color }); t.textContent = el.text; return t; }
  if (el.t === 'rect') return s('rect', { x: el.x, y: el.y, width: el.w, height: el.h, rx: 6, ...stroke, 'stroke-width': 3 });
  if (el.t === 'circle') return s('circle', { cx: el.cx, cy: el.cy, r: el.r, ...stroke, 'stroke-width': 3 });
  if (el.t === 'path') return s('path', { d: el.d, ...stroke });
  let d = `M${el.x1} ${el.y1} L${el.x2} ${el.y2}`;
  if (el.t === 'arrow') {
    const a = Math.atan2(el.y2 - el.y1, el.x2 - el.x1), n = 12;
    d += ` M${el.x2 - n * Math.cos(a - 0.45)} ${el.y2 - n * Math.sin(a - 0.45)} L${el.x2} ${el.y2} L${el.x2 - n * Math.cos(a + 0.45)} ${el.y2 - n * Math.sin(a + 0.45)}`;
  }
  return s('path', { d, ...stroke });
}

// Builds the SVG for a list of cues and returns paint(localTime, full): the
// board is a pure function of time, so seeking and playing always agree.
function makeBoard(svg, cues, theme) {
  svg.replaceChildren();
  const items = [];
  cues.forEach((c) => c.elements.forEach((el, k) => {
    const node = drawElement(el, theme);
    svg.append(node);
    items.push({ node, text: el.t === 'text', t: c.t, dur: c.dur, k, n: c.elements.length });
  }));
  return (time, full) => {
    for (const it of items) {
      const p = full ? 1 : Math.max(0, Math.min(1, ((time - it.t) / it.dur) * it.n - it.k));
      if (it.text) it.node.setAttribute('opacity', p);
      else { it.node.setAttribute('stroke-dashoffset', 1 - p); it.node.setAttribute('opacity', p > 0 ? 1 : 0); }
    }
  };
}

function timedFigure(className, assetUrl) {
  const visual = h('div', { class: 'illustration-visual' });
  const caption = h('figcaption', { class: 'muted' });
  const element = h('figure', { class: className, hidden: true }, visual, caption);
  let active, fallback;
  return {
    element,
    show(next, placeholder = '') {
      if (next === active && placeholder === fallback) return;
      active = next;
      fallback = placeholder;
      if (!next) {
        visual.textContent = placeholder;
        caption.textContent = '';
        return;
      }
      const image = h('img', { alt: next.alt });
      image.onerror = () => { if (active === next) visual.textContent = 'Illustration unavailable'; };
      image.src = assetUrl('images', next.file);
      visual.replaceChildren(image);
      caption.textContent = next.kind === 'source' ? `Source PDF · page ${next.page}` : 'AI-generated illustration';
    },
  };
}

// ------------------------------------------------------------------ player
function player(L, overview, initialChapter, mediaRoot, settings = {}) {
  const sample = !!mediaRoot;
  const assetUrl = (kind, file) => sample ? `${mediaRoot}/${encodeURIComponent(file)}`
    : `/api/lessons/${L.id}/${kind}/${encodeURIComponent(file)}`;
  const secs = L.sections;
  const { offsets, total } = chapterTimeline(secs);
  secs.forEach((x) => { let w = 0; x.sentences.forEach((sn) => { sn.start = (x.audio.words[w] || { s: x.audio.duration }).s; w += sn.text.split(/\s+/).length; }); });
  const st = { sec: -1, theme: L.options.board === 'white' ? 'white' : 'chalk', full: false, tab: 'transcript', tutor: null, quizDone: new Set(), answers: {} };
  const sourceKind = L.options?.source_kind;
  const source = sourceKind === 'transcript' ? 'transcript' : sourceKind === 'text' ? 'source text' : 'paper';
  const audio = new Audio(); audio.preload = 'auto';
  const clip = sample ? null : lessonClip(L, audio, () => st.sec, settings.video);
  let recorder;
  let paint = () => {}, raf = 0, pendingSeek = null, playOnLoad = false;

  const svg = s('svg', { viewBox: '0 0 800 520', role: 'img', 'aria-label': 'Lesson board' });
  const sideFigure = timedFigure('illustration', assetUrl);
  const boardFigure = timedFigure('illustration board-art', assetUrl);
  const wrap = h('div', { class: 'boardwrap' }, svg, boardFigure.element);
  const boardMedia = h('div', { class: 'board-media' }, wrap, sideFigure.element);
  let images = [], sourceImages = [], generatedImages = [];
  const title = h('h1', {});
  const isPlaying = () => pendingSeek !== null ? playOnLoad : !audio.paused;
  const playBtn = h('button', { class: 'play', onclick: () => {
    if (pendingSeek !== null) { playOnLoad = !playOnLoad; renderPlay(); }
    else if (audio.paused) playAudio();
    else audio.pause();
  } });
  const clock = h('div', { style: 'font-variant-numeric:tabular-nums;font-size:14px' });
  const scrub = h('input', { type: 'range', min: 0, max: total, step: 0.05, value: 0, 'aria-label': 'Seek narration', oninput: () => seek(Number(scrub.value)) });
  const chapterButtons = secs.map((section, index) => {
    const label = `${index + 1}. ${section.title} · ${fmt(offsets[index])}`;
    return h('button', { type: 'button', title: label, 'aria-label': label, onclick: () => seek(offsets[index]) }, String(index + 1));
  });
  chapterButtons.forEach((button, index) => { button.style.flexGrow = secs[index].audio.duration; });
  const markers = h('div', { class: 'chapter-markers', role: 'group', 'aria-label': 'Jump to chapter' }, chapterButtons);
  const timeline = h('div', { class: 'chapter-timeline' }, markers, scrub);
  const speed = h('select', { 'aria-label': 'Playback speed', onchange: () => { audio.playbackRate = Number(speed.value); } },
    [0.75, 1, 1.25, 1.5].map((v) => h('option', { value: v, selected: v === 1 }, v + '×')));
  const outlineButtons = secs.map((section, index) => h('button', { class: 'navbtn', onclick: () => seek(offsets[index]) },
    h('span', { class: 'n' }, String(index + 1)), h('span', { class: 'grow' }, section.title), h('span', { class: 't' }, fmt(offsets[index]))));
  const outline = h('div', {}, outlineButtons), pane = h('div', { class: 'pane' }), warn = h('div', {}), imageNotice = h('div', {});
  const seg = (label, opts) => h('div', { class: 'seg', role: 'group', 'aria-label': label }, opts.map(([text, on, fn]) => h('button', { 'aria-pressed': String(on()), onclick: (e) => { fn(); [...e.target.parentNode.children].forEach((b, i) => b.setAttribute('aria-pressed', String(opts[i][1]()))); } }, text)));
  const tabs = h('div', { class: 'tabs', role: 'tablist' }, (sample ? ['transcript'] : ['transcript', 'quiz', 'ask']).map((t) => h('button', { role: 'tab', 'data-tab': t, onclick: () => setTab(t) }, t === 'ask' ? 'Ask' : t[0].toUpperCase() + t.slice(1))));

  const now = () => (st.sec < 0 ? 0 : offsets[st.sec] + (pendingSeek ?? audio.currentTime));
  function renderImage(local) {
    const atTime = (image) => image.t <= local;
    const side = st.full ? images : sourceImages;
    sideFigure.element.hidden = !side.length;
    sideFigure.show(side.findLast(atTime), side.length ? 'Illustration appears during narration' : '');
    boardFigure.element.hidden = st.full || !generatedImages.length;
    if (!boardFigure.element.hidden && !st.tutor) {
      boardFigure.show(generatedImages.findLast(atTime), 'Illustration appears during narration');
    } else boardFigure.show(undefined);
  }
  function rebuildBoard() {
    wrap.className = 'boardwrap' + (st.theme === 'white' ? ' white' : '');
    paint = st.tutor ? makeBoard(svg, [{ t: 0, dur: 1.5, elements: st.tutor }], st.theme) : makeBoard(svg, secs[st.sec].cues, st.theme);
    st.tutorAt = performance.now();
  }
  function loadSection(i, at, autoplay) {
    st.sec = i; st.tutor = null; pendingSeek = at; playOnLoad = autoplay;
    audio.src = assetUrl('audio', secs[i].audio.file);
    const chapterRoute = `${overview}/chapter-${i + 1}`;
    if (location.hash !== chapterRoute) history.replaceState(null, '', chapterRoute);
    title.textContent = (i + 1) + '. ' + secs[i].title;
    for (const buttons of [chapterButtons, outlineButtons]) {
      buttons.forEach((button, index) => button.setAttribute('aria-current', index === i ? 'step' : 'false'));
    }
    images = secs[i].images ?? [];
    sourceImages = images.filter((image) => image.kind === 'source');
    generatedImages = images.filter((image) => image.kind === 'generated');
    rebuildBoard(); renderPane(); renderWarn(); renderPlay(); clip?.render();
  }
  function seek(t) {
    const { index, local } = chapterPosition(offsets, total, t);
    if (index !== st.sec) loadSection(index, local, isPlaying());
    else {
      if (pendingSeek !== null) pendingSeek = local;
      else audio.currentTime = Math.min(local, audio.duration);
      if (st.tutor) { st.tutor = null; rebuildBoard(); }
    }
    frame(true);
  }
  audio.onended = () => {
    const due = L.quiz.some((q) => q.after_section === st.sec) && !st.quizDone.has(st.sec);
    const ending = chapterEnding(st.sec, secs.length, due);
    if (ending === 'quiz') { st.quizDone.add(st.sec); setTab('quiz'); }
    else if (ending === 'advance') loadSection(st.sec + 1, 0, true);
    renderPlay();
  };
  function renderPlay() {
    playBtn.setAttribute('aria-label', isPlaying() ? 'Pause narration' : 'Play narration');
    playBtn.textContent = isPlaying() ? '❚❚' : '▶';
  }
  function playAudio() {
    audio.play().catch((error) => {
      if (error.name !== 'AbortError') warn.replaceChildren(msg('Narration could not start. Try Play again.'));
      renderPlay();
    });
  }
  audio.onplay = audio.onpause = () => {
    if (!audio.paused) clip?.pause();
    renderPlay();
  };
  audio.onloadedmetadata = () => {
    if (pendingSeek === null) return;
    audio.currentTime = Math.min(pendingSeek, audio.duration);
    pendingSeek = null;
    audio.playbackRate = Number(speed.value);
    if (playOnLoad) playAudio();
    renderPlay();
  };
  audio.onerror = () => {
    pendingSeek = null;
    renderPlay();
    warn.replaceChildren(msg('The audio for this chapter could not be loaded.'));
  };

  let lastLine = -1;
  function frame(force) {
    const local = pendingSeek ?? audio.currentTime;
    if (st.tutor) paint((performance.now() - st.tutorAt) / 1000, false); else paint(local, st.full);
    renderImage(local);
    const t = now();
    if (document.activeElement !== scrub) scrub.value = t;
    clock.textContent = fmt(t) + ' / ' + fmt(total);
    if (st.tab === 'transcript') {
      const sn = secs[st.sec].sentences; let cur = 0;
      for (let i = 0; i < sn.length; i++) if (sn[i].start <= local + 0.01) cur = i;
      if (cur !== lastLine || force) {
        lastLine = cur;
        [...pane.querySelectorAll('.line')].forEach((b, i) => { b.className = 'line' + (i === cur ? ' now' : i < cur ? ' past' : ''); });
      }
    }
  }
  function loop() { frame(false); raf = requestAnimationFrame(loop); }

  function renderWarn() {
    const current = L.flags.filter((f) => f.section === st.sec || f.section == null);
    const fl = current.filter((f) => f.gate !== 'media');
    imageNotice.replaceChildren(...current.filter((f) => f.gate === 'media').map((f) => msg(f.text)));
    warn.replaceChildren(...(fl.length ? [h('details', { class: 'msg' }, h('summary', {}, fl.length + (fl.length === 1 ? ' warning' : ' warnings') + ' on this lesson'),
      h('ul', {}, fl.map((f) => h('li', {}, f.text))))] : []));
  }
  function setTab(t) { st.tab = t; renderPane(); }
  function renderPane() {
    recorder?.dispose(); recorder = null;
    [...tabs.children].forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === st.tab)));
    lastLine = -1;
    if (st.tab === 'transcript') {
      pane.replaceChildren(...secs[st.sec].sentences.map((sn) => h('button', { class: 'line', onclick: () => seek(offsets[st.sec] + sn.start) },
        h('span', { class: 't' }, fmt(offsets[st.sec] + sn.start)), h('span', {}, sn.text))));
    } else if (st.tab === 'quiz') {
      const qs = L.quiz.map((q, i) => ({ q, i })).filter((x) => x.q.after_section === st.sec);
      pane.replaceChildren(h('div', { class: 'eyebrow' }, 'Check-in after chapter ' + (st.sec + 1)),
        ...(qs.length ? qs.map(({ q, i }) => {
          const picked = st.answers[i];
          return h('div', { style: 'display:flex;flex-direction:column;gap:8px' }, h('strong', {}, q.question),
            q.flagged ? msg(`This question could not be verified against the ${source}.`) : null,
            q.options.map((o, k) => h('button', { class: 'opt' + (picked == null ? '' : k === q.correct ? ' right' : k === picked ? ' wrong' : ''),
              onclick: () => { st.answers[i] = k; renderPane(); } }, o)),
            picked != null ? h('div', { class: 'bubble' }, (picked === q.correct ? 'Correct. ' : 'Not quite. ') + q.explain) : null);
        }) : [h('div', { class: 'muted' }, 'No questions for this chapter.')]));
      if (st.sec + 1 < secs.length && audio.ended) {
        pane.append(h('button', { class: 'primary', onclick: () => {
          st.tab = 'transcript'; loadSection(st.sec + 1, 0, true);
        } }, 'Continue the lesson'));
      }
    } else {
      const thread = h('div', { style: 'display:flex;flex-direction:column;gap:10px' });
      const q = h('textarea', { rows: 3, placeholder: 'Pauses the lesson while you ask' });
      recorder = recordQuestion(settings.transcription, (text) => {
        q.value = q.value.trim() ? q.value.trimEnd() + '\n' + text : text; q.focus();
      });
      const draw = h('input', { type: 'checkbox', checked: true });
      const send = h('button', { class: 'primary', onclick: async () => {
        const text = q.value.trim(); if (!text) return;
        audio.pause(); send.disabled = true; thread.append(h('div', { class: 'bubble me' }, text)); q.value = '';
        const wait = h('div', { class: 'muted', role: 'status' }, `Reading the ${source}…`); thread.append(wait);
        try {
          const a = await api('/lessons/' + L.id + '/ask', { method: 'POST', json: { question: text, draw: draw.checked } });
          wait.replaceWith(h('div', { class: 'bubble' }, a.answer,
            a.quote ? h('blockquote', { class: 'quote' }, (a.grounded ? `From the ${source}: ` : `Quote not found in the ${source}, treat with care: `) + '“' + a.quote + '”') : h('div', { class: 'quote' }, 'No supporting passage was cited.'),
            a.elements.length ? h('button', { onclick: () => { st.tutor = a.elements; rebuildBoard(); } }, 'Show drawing on the board') : null));
          if (a.elements.length) { st.tutor = a.elements; rebuildBoard(); }
        } catch (e) { wait.replaceWith(msg(e.message)); }
        send.disabled = false;
      } }, 'Ask');
      pane.replaceChildren(thread, h('label', {}, `Ask about this ${source}`, q), recorder.el,
        h('label', { class: 'check' }, draw, 'Draw the answer on the board'),
        h('div', { class: 'muted' }, 'Questions use the current tutor and board model settings. Their usage or charges apply.'),
        h('div', { class: 'row' }, send, h('button', { onclick: () => { st.tutor = null; rebuildBoard(); } }, 'Back to lesson board')));
    }
  }

  view.replaceChildren(h('div', { class: 'player' },
    h('aside', { class: 'card' }, sample ? h('div', { class: 'eyebrow' }, 'Sample lesson') : null,
      h('h2', {}, 'Lesson plan'), h('div', { class: 'muted' }, L.title),
      !sample ? h('div', { class: 'eyebrow' }, 'Source: ' + ({ transcript: 'Audio transcript', text: 'Submitted text' }[sourceKind] || 'PDF')) : null,
      h('div', { class: 'eyebrow' }, 'You will be able to'), h('ul', { style: 'margin:0;padding-left:18px;font-size:14px' }, L.plan.objectives.map((o) => h('li', {}, o))),
      h('a', { href: overview }, 'Lesson overview'),
      h('div', { class: 'eyebrow' }, 'Chapters'), outline, sample
        ? h('a', { href: `${SAMPLE_ROOT}/source.pdf` }, 'Read the sample source PDF')
        : h('a', { href: '#/lesson/' + L.id + '/report' }, 'Eval report')),
    h('section', {},
      h('div', { class: 'row', style: 'justify-content:space-between' }, title, h('div', { class: 'row' },
        seg('Board surface', [['Chalkboard', () => st.theme === 'chalk', () => { st.theme = 'chalk'; rebuildBoard(); }], ['Whiteboard', () => st.theme === 'white', () => { st.theme = 'white'; rebuildBoard(); }]]),
        seg('Board mode', [['Draw along', () => !st.full, () => { st.full = false; }], ['Full board', () => st.full, () => { st.full = true; }]]))),
      boardMedia, h('div', { class: 'bar' }, playBtn, clock, timeline, speed), clip?.panel, imageNotice, warn),
    h('aside', { class: 'card side' }, tabs, pane)));
  loadSection(initialChapter, 0, false); loop();
  cleanup = () => { recorder?.dispose(); clip?.dispose(); cancelAnimationFrame(raf); audio.onloadedmetadata = null; audio.pause(); audio.removeAttribute('src'); audio.load(); };
}

// ------------------------------------------------------------------ report
async function report(L) {
  const R = await api('/lessons/' + L.id + '/report');
  view.replaceChildren(h('div', { class: 'narrow' },
    h('div', { class: 'row' }, h('h1', { class: 'grow' }, 'Eval report'), h('a', { href: '#/lesson/' + L.id }, 'Back to the lesson')),
    h('div', { class: 'muted' }, L.title),
    h('div', { class: 'grid' }, R.gates.map((g) => h('div', { class: 'card' }, h('div', { class: g.passed ? 'pass' : 'fail' }, g.passed ? 'Pass' : 'Fail'), h('h2', {}, g.title),
      h('div', { class: 'muted' }, g.checks.filter((c) => c.passed).length + ' of ' + g.checks.length + ' checks passed')))),
    R.gates.map((g) => h('div', { class: 'card' }, h('h2', {}, g.title), h('div', { class: 'scroll' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Result', 'Check', 'Section', 'Evidence'].map((t) => h('th', {}, t)))),
      h('tbody', {}, g.checks.map((c) => h('tr', {}, h('td', { class: c.passed ? 'pass' : 'fail' }, c.score != null ? c.score + '/5' : c.passed ? 'Pass' : 'Fail'),
        h('td', {}, c.name), h('td', {}, c.section == null ? 'All' : String(c.section + 1)), h('td', {}, c.evidence)))))))),
    h('div', { class: 'card' }, h('h2', {}, 'Reported, not gated'),
      h('div', { class: 'muted' }, 'Redo rounds used: ' + Object.entries(R.redos).map(([k, v]) => k + ' ' + v).join(', ') + '. Cost is shown only where the provider returns it.'),
      h('div', { class: 'scroll' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Component', 'Provider', 'Model', 'Calls', 'Tokens in', 'Tokens out', 'Characters', 'Seconds', 'Cost'].map((t) => h('th', {}, t)))),
        h('tbody', {}, R.usage.map((u) => h('tr', {}, [u.component, u.provider, u.model, u.calls, u.in_tokens ?? '', u.out_tokens ?? '', u.chars ?? '', u.seconds.toFixed(1), u.cost_usd == null ? 'not reported' : '$' + u.cost_usd.toFixed(4)].map((v) => h('td', {}, String(v)))))))))));
}

// ------------------------------------------------------------------ models
const LOCAL_MODELS = 'http://127.0.0.1:8080';
const PROVIDER_LABELS = {
  anthropic: 'Claude (Anthropic API key)', openai: 'OpenAI (API key)', google: 'Gemini (Google API key)',
  openrouter: 'OpenRouter (manual API key)', 'openrouter-connected': 'Connected OpenRouter (OpenRouter credits)',
  chatgpt: 'Using ChatGPT plan (plan usage or credits)', grok: 'Direct Grok (developer API billing)',
  elevenlabs: 'ElevenLabs (API key)', demo: 'Demo (no key)',
  minimax: 'MiniMax',
};
const CONNECTION_RESULTS = {
  connected: 'Connection ready. Your model selections and saved API keys were not changed.',
  cancelled: 'Authorization was cancelled. Your previous connection was not changed.',
  expired: 'This authorization attempt expired or did not match this browser. Try connecting again.',
  failed: 'Authorization could not be completed. Your previous connection was not changed. Try reconnecting.',
  'plan-not-authorized': 'ChatGPT plan use was not authorized. Check your plan and consent, then reconnect.',
};

async function renderConnections(panel, reloadCatalogs) {
  const note = h('div');
  if (location.origin !== LOCAL_MODELS) {
    panel.replaceChildren(h('h2', {}, 'Connected accounts'),
      h('p', { class: 'muted' }, 'Manage your connections at ', h('a', { href: LOCAL_MODELS + '/#/models' }, LOCAL_MODELS), '.'));
    return;
  }
  const external = (href, label) => h('a', { href, target: '_blank', rel: 'noopener noreferrer' }, label);
  async function action(button, run) {
    button.disabled = true;
    try { await run(); } catch (e) { note.replaceChildren(msg(e.message)); }
    finally { button.disabled = false; }
  }
  const start = (provider, account) => async ({ currentTarget }) => action(currentTarget, async () => {
    const result = await api(`/connections/${provider}/start`, { method: 'POST', json: { account: account || null } });
    location.assign(result.url);
  });
  const disconnect = (provider, confirmed) => async ({ currentTarget }) => action(currentTarget, async () => {
    const { revoked } = await api('/connections/' + provider, { method: 'DELETE' });
    await refresh();
    reloadCatalogs();
    note.replaceChildren(msg(revoked ? confirmed : 'Signed out locally. Revoke app access in ChatGPT Settings.', revoked));
  });
  async function refresh() {
    const { chatgpt, openrouter } = await api('/connections');
    const active = chatgpt.accounts.find((account) => account.id === chatgpt.active);
    const picker = h('select', {}, h('option', { value: '', selected: !active }, 'Register another account'),
      chatgpt.accounts.map((account) => h('option', { value: account.id, selected: account.id === chatgpt.active }, account.label)));
    panel.replaceChildren(h('h2', {}, 'Connected accounts'), h('div', { class: 'grid' },
      h('section', {}, h('h3', {}, 'ChatGPT plan'), h('p', { class: 'muted' },
        active ? 'Active account: ' + active.label : 'Not signed in. Use eligible ChatGPT plan usage or credits for text.'),
        chatgpt.accounts.length ? h('label', {}, 'ChatGPT account', picker) : null,
        h('div', { class: 'row' }, h('button', { onclick: (e) => start('chatgpt', picker.value)(e) }, 'Continue with ChatGPT'),
          active ? h('button', { onclick: disconnect('chatgpt', 'Signed out of ChatGPT.') }, 'Sign out of ChatGPT') : null),
        external('https://chatgpt.com/#settings/Usage', 'Manage ChatGPT usage')),
      h('section', {}, h('h3', {}, 'OpenRouter'), h('p', { class: 'muted' }, openrouter.connected
        ? 'Connected. Text and narration use this account’s OpenRouter credits.'
        : 'Not connected. Authorize OpenRouter to use its credits for text and narration.'),
        h('div', { class: 'row' }, h('button', { onclick: start('openrouter-connected') },
          openrouter.connected ? 'Reconnect OpenRouter' : 'Connect OpenRouter'),
          openrouter.connected ? h('button', { onclick: disconnect('openrouter-connected', 'Disconnected locally. To revoke the key, open OpenRouter key settings.') }, 'Disconnect OpenRouter') : null),
        h('div', { class: 'row' }, external('https://openrouter.ai/credits', 'Manage OpenRouter credits'),
          external('https://openrouter.ai/settings/keys', 'OpenRouter key settings')))),
    note);
  }
  await refresh();
}

async function models(result) {
  const S = await api('/settings');
  const note = h('div');
  const panel = h('div', { class: 'card' }, h('h2', {}, 'Connected accounts'));
  const rows = Object.entries(S.labels).map(([id, label]) => {
    const voice = id === 'voice', cfg = S.components[id] || {}, fixed = S.capability_models[id];
    const list = h('datalist', { id: 'dl-' + id });
    const choices = fixed ? Object.keys(fixed) : voice ? S.voice_providers : S.text_providers;
    const prov = h('select', {}, h('option', { value: '' }, 'Choose…'), choices.map((p) => h('option', { value: p, selected: cfg.provider === p }, PROVIDER_LABELS[p] || p)));
    const model = h('input', { type: 'text', value: cfg.model || '', readOnly: !!fixed, placeholder: voice ? 'Voice id' : 'Model id' });
    model.setAttribute('list', 'dl-' + id);
    const billing = h('select', {}, h('option', { value: '' }, 'Choose billing…'),
      Object.entries(S.billing_labels).filter(([value]) => id !== 'video' || value === 'payg')
        .map(([value, label]) => h('option', { value, selected: cfg.billing === value }, label)));
    const billingField = h('label', {}, 'MiniMax billing', billing);
    const hint = h('div', { class: 'muted' });
    let request = 0;
    const load = async () => {
      const version = ++request;
      list.replaceChildren(); hint.textContent = '';
      billingField.hidden = prov.value !== 'minimax';
      if (fixed) { model.value = fixed[prov.value] || ''; return; }
      if (!prov.value) return;
      if (prov.value === 'demo') { model.value = 'demo'; return; }
      try {
        const ms = await api('/models/' + prov.value + '?kind=' + (voice ? 'voice' : 'text') + '&billing=' + billing.value);
        if (version !== request) return;
        list.replaceChildren(...ms.map((m) => h('option', { value: m.id }, m.name)));
        hint.textContent = ms.length + ' available. Start typing to pick one.';
      } catch (e) { if (version === request) hint.textContent = e.message; }
    };
    prov.onchange = () => { model.value = ''; billing.value = ''; load(); };
    billing.onchange = load;
    load();
    return { id, prov, model, billing, fixed, load, el: h('div', { class: 'comp' },
      h('div', {}, h('strong', {}, label), hint), h('label', {}, 'Provider', prov),
      h('label', {}, voice ? 'Voice' : 'Model', model, list), billingField) };
  });
  const keys = Object.entries(S.keys).map(([p, state]) => ({ p, input: h('input', { type: 'password', autocomplete: 'off', placeholder: state === 'env' ? 'Set by environment variable' : state === 'saved' ? 'Saved. Paste to replace' : 'Paste key', disabled: state === 'env' }) }));
  const save = async () => {
    const components = {};
    rows.forEach((r) => {
      if (!r.prov.value) return;
      components[r.id] = { provider: r.prov.value, model: r.model.value };
      if (r.prov.value === 'minimax') components[r.id].billing = r.billing.value;
    });
    const ks = {}; keys.forEach((k) => { if (k.input.value.trim()) ks[k.p] = k.input.value; });
    try { await api('/settings', { method: 'PUT', json: { components, keys: ks } }); route(); }
    catch (e) { note.replaceChildren(msg(e.message)); }
  };
  view.replaceChildren(h('div', { class: 'narrow' }, h('h1', {}, 'Models'),
    h('div', { class: 'muted' }, 'Pick a provider and model for each part of the lesson. Parts are independent. Save keys first so model lists can load.'),
    result ? msg(result, result === CONNECTION_RESULTS.connected) : null,
    panel,
    h('div', { class: 'card' }, h('h2', {}, 'API keys'), h('div', { class: 'muted' }, 'Keys are stored in the app database on the server and are never sent back to the browser.'),
      h('div', { class: 'grid' }, keys.map((k) => h('label', {},
        ({ minimax: 'MiniMax · Pay as you go', 'minimax-m-plan': 'MiniMax · M Plan or Credits' })[k.p] || k.p, k.input)))),
    h('div', { class: 'card' }, h('h2', {}, 'Components'), rows.map((r) => r.el),
      h('div', { class: 'muted' }, 'Voices that return no word timestamps still work; timing is then estimated and the lesson is flagged.')),
    note,
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: save }, 'Save'),
      h('button', { onclick: () => { rows.filter((r) => !r.fixed).forEach((r) => { r.prov.value = 'demo'; r.model.value = 'demo'; }); save(); } }, 'Use demo for lesson components'),
      h('span', { class: 'muted' }, 'The demo provider needs no keys and produces placeholder lessons with silent audio.'))));
  renderConnections(panel, () => rows.forEach((row) => row.load()))
    .catch((e) => panel.append(msg(e.message)));
}

// ------------------------------------------------------------------ MCP review
async function submissions(id) {
  const hash = location.hash, path = '/mcp-submissions';
  const kind = (source) => ({ arxiv: 'arXiv', pdf: 'PDF upload', text: 'Source text' })[source];
  const panel = h('div', { class: 'narrow mcp-review' }, h('h1', {}, 'MCP submissions'));
  view.replaceChildren(panel);
  if (!id) {
    const pending = await api(path);
    if (location.hash !== hash) return;
    panel.append(h('p', { class: 'muted' }, 'Agents can submit sources, but only you can start a lesson.'),
      h('div', { class: 'row' }, h('button', { onclick: route }, 'Refresh submissions')),
      h('div', { class: 'card list' }, pending.length ? pending.map((item) => h('div', { class: 'item' },
        h('div', { class: 'grow' }, h('strong', {}, item.title),
          h('div', { class: 'muted' }, `${kind(item.source_kind)} · ${item.client_id}`)),
        h('a', { href: '#/submissions/' + item.id, 'aria-label': 'Review ' + item.title }, 'Review submission')))
        : h('div', { class: 'muted' }, 'No submissions waiting for approval.')));
    return;
  }
  const apiPath = path + '/' + encodeURIComponent(id);
  const item = await api(apiPath);
  if (location.hash !== hash) return;
  const note = h('div');
  async function decide(action) {
    approve.disabled = reject.disabled = true;
    try {
      const result = await api(apiPath + '/' + action, {
        method: 'POST', json: action === 'approve' ? { route_revision: item.route_revision } : {},
      });
      if (location.hash !== hash) return;
      if (result.lesson_id) location.hash = '#/lesson/' + result.lesson_id;
      else content.replaceChildren(h('h2', {}, item.title), msg('Submission rejected. No lesson was generated.', true));
    } catch (e) {
      note.replaceChildren(msg(e.message), h('button', { onclick: route }, 'Reload submission'));
    } finally {
      approve.disabled = !item.route_revision;
      reject.disabled = false;
    }
  }
  const approve = h('button', { class: 'primary', disabled: !item.route_revision, onclick: () => decide('approve') }, 'Approve and generate');
  const reject = h('button', { onclick: () => decide('reject') }, 'Reject submission');
  const content = h('div', { class: 'card' },
    h('h2', {}, item.title),
    h('div', { class: 'muted' }, `Submitted by ${item.client_id} · ${kind(item.source_kind)} · ${item.source_ref}`),
    h('div', {}, `Audience: ${{ undergrad: 'Undergraduate', beginner: 'Beginner', researcher: 'Researcher', expert: 'Expert' }[item.audience]} · Length: ${item.length}`),
    h('label', {}, 'Validated source text', h('textarea', { class: 'source-text', readOnly: true, value: item.source_text })),
    h('h2', {}, 'Lesson models'),
    item.routing_error ? msg(item.routing_error) : h('ul', {},
      item.routes.map((r) => h('li', {}, `${r.component}: ${[PROVIDER_LABELS[r.provider] || r.provider,
        r.model, billingLabels[r.billing]].filter(Boolean).join(' · ')}`))),
    item.routing_error ? h('a', { href: '#/models' }, 'Configure lesson models') : null,
    h('p', { class: 'muted' }, 'Approval starts generation. Configured providers may receive the source text and charge for the lesson. You can review the generated plan before narration.'),
    h('div', { class: 'row' }, approve, reject), note);
  panel.append(h('div', {}, h('a', { href: '#/submissions' }, 'Back to submissions')), content);
}

// ------------------------------------------------------------------ router
function route() {
  if (cleanup) { cleanup(); cleanup = null; }
  const parts = location.hash.replace(/^#\/?/, '').split('/');
  const result = parts[0] === 'models' && Object.hasOwn(CONNECTION_RESULTS, parts[2]) ? CONNECTION_RESULTS[parts[2]] : null;
  if (parts[0] === 'models' && parts.length > 1) history.replaceState(null, '', '/#/models');
  document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('on', a.dataset.nav ===
    (['models', 'transcribe', 'submissions'].includes(parts[0]) ? parts[0] : 'home')));
  const run = parts[0] === 'lesson' && parts[1] ? lesson(parts[1], parts[2])
    : parts[0] === 'sample' ? sampleLesson(parts[1]) : parts[0] === 'models' ? models(result)
    : parts[0] === 'submissions' ? submissions(parts[1]) : home();
  Promise.resolve(run).catch((e) => view.replaceChildren(h('div', { class: 'narrow' }, msg(e.message))));
}
window.addEventListener('hashchange', route);
route();
