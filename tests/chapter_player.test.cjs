const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.dataset = {};
    this.style = {};
    this.hidden = false;
    this.className = '';
  }
  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === 'data-tab') this.dataset.tab = value;
  }
  addEventListener(event, fn) { this.listeners[event] = fn; }
  click() { this.listeners.click({ target: this }); }
  pause() {}
  append(child) {
    if (child instanceof Element) child.parentNode = this;
    this.children.push(child);
  }
  replaceChildren(...children) { this.children = []; children.forEach((child) => this.append(child)); }
  set textContent(text) { this.replaceChildren(text); }
  querySelectorAll(selector) {
    return descendants(this).filter((el) => el.className.split(' ').includes(selector.slice(1)));
  }
}

function descendants(node) {
  return node.children.flatMap((child) => child instanceof Element ? [child, ...descendants(child)] : []);
}

function setup() {
  const root = new Element('main');
  const location = { hash: '#/sample' };
  let audio, frame;
  class Audio {
    constructor() { audio = this; this.paused = true; this.currentTime = 0; }
    set src(url) {
      this.url = url; this.currentTime = 0; this.paused = true; this.ended = false;
    }
    metadata(duration) { this.duration = duration; this.onloadedmetadata(); }
    play() { this.paused = false; this.onplay(); return Promise.resolve(); }
    end() {
      this.currentTime = this.duration; this.paused = true; this.ended = true; this.onended();
    }
  }
  const context = vm.createContext({
    Audio, performance, location, window: { addEventListener() {} },
    history: { replaceState: (_, __, url) => { location.hash = url; } },
    fetch: () => new Promise(() => {}),
    requestAnimationFrame: (fn) => { frame = fn; },
    document: {
      getElementById: () => root, querySelectorAll: () => [],
      createElement: (tag) => new Element(tag), createElementNS: (_, tag) => new Element(tag),
    },
  });
  vm.runInContext(script, context);
  const sections = [10, 20, 30, 40].map((duration, index) => ({
    title: `Chapter ${index + 1}`, audio: { file: `${index}.mp3`, duration, words: [{ s: 0 }] },
    sentences: [{ text: `Narration ${index + 1}` }], cues: [],
  }));
  context.fixture = {
    id: 'fixture', title: 'Fixture lesson', options: {}, plan: { objectives: [] }, sections, flags: [],
    quiz: [0, 1].map((index) => ({
      after_section: index, question: `Quiz ${index + 1}`, correct: 0, options: ['Answer'], explain: 'Explanation',
    })),
  };
  const start = () => context.player(context.fixture, '#/lesson/fixture', 0, null);
  const markers = () => descendants(root).find((el) => el.className === 'chapter-markers').children;
  const current = () => markers().findIndex((el) => el.attributes['aria-current'] === 'step');
  const button = (label) => descendants(root).find((el) => el.tag === 'button' && el.children.includes(label));
  return { start, current, markers, button, root, sections, location, get audio() { return audio; }, frame: () => frame() };
}

test('chapter one advances with a quiz; later check-ins still pause and Continue resumes narration', () => {
  const player = setup();
  player.start();
  const { audio } = player;
  audio.metadata(10);
  audio.play();
  audio.end();
  assert.equal(player.current(), 1);
  audio.metadata(20);
  assert.equal(audio.paused, false);
  audio.end();
  assert.equal(player.current(), 1);
  assert.equal(audio.paused, true);
  player.button('Continue the lesson').click();
  audio.metadata(30);
  assert.equal(player.current(), 2);
  assert.equal(audio.paused, false);
  audio.end();
  audio.metadata(40);
  assert.equal(player.current(), 3);
  assert.equal(player.location.hash, '#/lesson/fixture/chapter-4');
  assert.equal(audio.paused, false);
  audio.end();
  assert.equal(player.current(), 3);
  assert.equal(audio.paused, true);
});

test('scrubbing and chapter jumps use cumulative time and keep the intended playback state', () => {
  const player = setup();
  player.start();
  const { audio, root } = player;
  audio.metadata(10);
  assert.equal(player.markers()[2].attributes['aria-label'], '3. Chapter 3 · 0:30');
  const scrub = descendants(root).find((el) => el.attributes['aria-label'] === 'Seek narration');
  scrub.value = 34;
  scrub.listeners.input();
  audio.metadata(30);
  assert.equal(player.current(), 2);
  assert.equal(audio.currentTime, 4);
  assert.equal(audio.paused, true);
  assert.ok(descendants(root).some((el) => el.className === 'line now' && el.children[1].children.includes('Narration 3')));
  audio.play();
  player.markers()[1].click();
  player.markers()[3].click();
  audio.metadata(40);
  assert.equal(player.current(), 3);
  assert.equal(audio.currentTime, 0);
  assert.equal(audio.paused, false);
});

test('generated art follows its cue inside the board while source provenance stays in the side card', () => {
  const player = setup();
  player.sections[0].images = [
    { kind: 'source', t: 1, alt: 'Source diagram', file: 'source.jpg', page: 2 },
    { kind: 'generated', t: 5, alt: 'Generated diagram', file: 'generated.jpg' },
  ];
  player.start();
  const { audio, root } = player;
  audio.metadata(10);
  const [boardArt, sideArt] = descendants(root).filter((el) => el.tag === 'figure');
  assert.equal(boardArt.parentNode.className, 'boardwrap');
  audio.currentTime = 4;
  player.frame();
  assert.equal(descendants(boardArt).some((el) => el.tag === 'img'), false);
  assert.equal(sideArt.children[1].children[0], 'Source PDF · page 2');
  audio.currentTime = 5;
  player.frame();
  const image = descendants(boardArt).find((el) => el.tag === 'img');
  assert.equal(image.attributes.alt, 'Generated diagram');
  image.onerror();
  assert.equal(boardArt.children[0].children[0], 'Illustration unavailable');
  player.button('Full board').click();
  player.frame();
  assert.equal(boardArt.hidden, true);
  assert.equal(sideArt.children[1].children[0], 'AI-generated illustration');
  player.button('Draw along').click();
  player.markers()[1].click();
  assert.equal(boardArt.hidden, true);
  assert.equal(sideArt.hidden, true);
});
