import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../plugin/assets/research-card.html', import.meta.url), 'utf8');
const script = html.match(/<script>([\s\S]+?)<\/script>/)[1];
const id = digit => '1:0:' + digit.repeat(64);
const root = id('1');
const related = id('2');
const next = id('3');
const head = '1:1:' + '4'.repeat(64);

function node(tagName, hidden = false) {
  return {
    tagName, hidden, children: [], attributes: {}, text: '',
    get textContent() { return this.text + this.children.map(child => child.textContent).join(''); },
    set textContent(value) { this.text = value; this.children = []; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.text = ''; this.children = children; },
    setAttribute(key, value) { this.attributes[key] = value; },
  };
}

function widget(locale = 'en-GB') {
  const records = node('div');
  const results = node('section', true);
  const notice = node('p', true);
  const nodes = {results, records, notice};
  const events = new Map();
  const messages = [];
  const styles = new Map();
  const parent = {postMessage: message => messages.push(message)};
  const document = {getElementById: name => nodes[name], createElement: node, documentElement: {style: {
    setProperty: (key, value) => styles.set(key, value), removeProperty: key => styles.delete(key),
  }}};
  let resize;
  results.getBoundingClientRect = () => ({height: results.hidden ? 0 : records.children.length * 60 + (notice.hidden ? 0 : 30)});
  runInNewContext(script, {
    window: {parent, addEventListener: (event, listener) => events.set(event, listener)}, document,
    CSS: {supports: (property, value) => property === 'color' && /^#[a-f0-9]{6}$/.test(value)},
    ResizeObserver: class { constructor(callback) { resize = callback; } observe() {} },
  });
  const deliver = (data, source = parent) => events.get('message')({source, data: {jsonrpc: '2.0', ...data}});
  const receive = (params, source) => deliver({method: 'ui/notifications/tool-result', params}, source);
  assert.equal(messages[0].method, 'ui/initialize');
  assert.deepEqual([...messages[0].params.appCapabilities.availableDisplayModes], ['inline']);
  deliver({id: 1, result: {hostContext: {locale, theme: 'dark', styles: {variables: {'--color-text-primary': '#eeeeee'}}}}});
  assert.equal(messages[1].method, 'ui/notifications/initialized');
  assert.equal(document.documentElement.style.colorScheme, 'dark');
  assert.equal(styles.get('--color-text-primary'), '#eeeeee');
  function text() {
    return records.children.map(article => article.children.map(element => [element.tagName, element.textContent]));
  }
  return {results, records, notice, messages, deliver, receive, resize, text};
}

const view = widget();
const recording = widget();
recording.receive({structuredContent: {
  view: 'recording', project: 'field-study', lab: 'trial', recording: 'ready',
  hooks: {postToolUse: {enabled: true, trust: 'trusted'}},
}});
assert.deepEqual(recording.text(), [[
  ['h2', 'Research recording'], ['p', 'Project field-study · Lab trial'], ['p', 'Recording is ready for this turn.'],
]]);
recording.receive({structuredContent: {
  view: 'recording', project: 'field-study', lab: null, recording: 'hooks_inactive',
  hooks: {postToolUse: {enabled: true, trust: 'modified'}},
}});
assert.deepEqual(recording.text(), [[
  ['h2', 'Research recording'], ['p', 'Project field-study'], ['p', 'Recording is inactive. Review the Naome hooks in Codex Settings.'],
]]);
view.receive({});
assert.equal(view.results.hidden, true);

const receipt = {
  structuredContent: {record_id: root, title: 'Water temperature', summary: 'Preview', project: 'internal-project', lab: 'internal-lab'},
  _meta: {'naome/research-block': {
    record_id: root, summary: 'The water remained stable during the test.' + ' ' + related,
    sources: ['Private technical source'], linked_records: [related],
    measurement: {quantity: 'temperature', value: 21.5, unit: 'degC'},
    coverage: {profile: 'instrument-time', selector: {start: 1, end: 2}},
  }},
};
view.receive(receipt, {});
assert.equal(view.results.hidden, true);
view.receive(receipt);
assert.deepEqual(view.text(), [[
  ['h2', 'Water temperature'],
  ['p', 'The water remained stable during the test.'],
  ['p', 'The measured temperature was 21.5 degC.'],
]]);
assert.equal(view.messages.at(-1).params.height, 60);
const sizeMessages = view.messages.length;
view.resize();
assert.equal(view.messages.length, sizeMessages);
view.deliver({method: 'ui/notifications/host-context-changed', params: {locale: 'de-DE'}});
assert.equal(view.text()[0][2][1], 'Für „temperature“ wurden 21.5 degC gemessen.');

const large = structuredClone(receipt);
large._meta['naome/research-block'].measurement_display = {quantity: 'count', value: '9007199254740993', unit: 'items'};
large._meta['naome/research-block'].summary = 'Read from output/private.json.';
view.receive(large);
assert.deepEqual(view.text(), [[['h2', 'Water temperature'], ['p', 'Für „count“ wurden 9007199254740993 items gemessen.']]]);

view.receive({structuredContent: {source: 'codex_archive_receipts', records: [
  {record_id: root, title: 'Latest result', preview: 'Short preview', captured_at: '2026-11-30T12:00:00Z'},
  {record_id: related, title: 'An earlier result'},
]}, _meta: {
  'naome/research-details': {[root]: {summary: 'The full saved result.', review: {state: 'refuted_by_reading'}}},
  'naome/research-summaries': {[related]: 'A readable summary from an older card.'},
}});
assert.deepEqual(view.text(), [
  [['h2', 'Latest result'], ['p', 'The full saved result.'], ['p', 'Der vorliegende Messwert widerspricht dieser Aussage.']],
  [['h2', 'An earlier result'], ['p', 'A readable summary from an older card.']],
]);

view.receive({structuredContent: {head, coverage: 'limited', hits: [
  {record_id: root, subject: 'Relevant result', snippet: 'A readable result from the source.',
    location: {pointer: '/fields/summary'}, links: [{role: 'evidence', target: related}]},
]}});
assert.deepEqual(view.text(), [[['h2', 'Relevant result'], ['p', 'A readable result from the source.']]]);
assert.equal(view.notice.textContent, 'Es kann weitere passende Forschungsergebnisse geben.');
view.receive({structuredContent: {head, coverage: 'complete', hits: []}});
assert.equal(view.notice.textContent, 'Keine Forschungsergebnisse gefunden.');
const receiptSearch = {source: 'codex_archive_receipts', coverage: 'limited', limited_coverage: true};
view.receive({structuredContent: {...receiptSearch, hits: []}});
assert.equal(view.notice.textContent, 'Keine Treffer in der über Codex gespeicherten Forschung.');
view.receive({structuredContent: {...receiptSearch, hits: [
  {record_id: root, subject: 'Bestätigtes Ergebnis', snippet: 'Die Messung wurde wiederholt.'},
]}});
assert.deepEqual(view.text(), [[['h2', 'Bestätigtes Ergebnis'], ['p', 'Die Messung wurde wiederholt.']]]);
assert.equal(view.notice.textContent, 'Durchsucht wurde nur Forschung, die über Codex gespeichert wurde.');
view.receive({structuredContent: {head, coverage: 'complete', mode: 'lexical', fallback_reason: 'model_unavailable',
  hits: [{record_id: root, subject: 'Bestätigtes Ergebnis', snippet: 'Die Messung wurde wiederholt.'}]}});
assert.equal(view.notice.textContent, 'Die semantische Suche war nicht verfügbar. Gesucht wurde nach Stichwörtern.');
view.receive({structuredContent: {head, coverage: 'index_incomplete', fallback_reason: 'model_unavailable', hits: []}});
assert.equal(view.notice.textContent, 'Keine Forschungsergebnisse gefunden. Die semantische Suche war nicht verfügbar. Gesucht wurde nach Stichwörtern. Es kann weitere passende Forschungsergebnisse geben.');
view.receive({isError: true, structuredContent: {display_error: true}});
assert.equal(view.notice.textContent, 'Die Forschung konnte nicht geöffnet werden.');

const question = widget('de-DE');
question.receive({structuredContent: {
  view: 'question', record_id: root, head, project: 'internal-project', lab: 'internal-lab', limited_coverage: true,
  coverage_reasons: ['candidate_budget', 'unavailable_input'],
  records: [
    {record_id: root, title: 'When did the bridge open?', kind: 'question'},
    {record_id: related, title: 'Opening date', kind: 'claim', text: 'historical-attribution'},
    {record_id: id('a'), title: 'Original reading', kind: 'occurrence'},
    {record_id: id('b'), title: 'What the register says', kind: 'derivation'},
    {record_id: id('c'), title: 'Policy record', kind: 'policy', text: 'Technical implementation notes.'},
    {record_id: next, title: 'Reassessment', kind: 'assessment', reassessed_from: related,
      reported_standing: 'unresolved', carried_open_tasks: [
        {code: 'establish-warrant', message: 'no decisive admitted argument'},
        {code: 'review-criterion', message: 'check the register against the dated edition', argument: related},
      ]},
  ],
}, _meta: {'naome/question-content': {
  [root]: {summary: 'Check the original local register.'},
  [id('a')]: {measurement: {positions: ['4', '8'], unit: 'mm'}},
  [id('b')]: {summary: 'The register mentions the bridge without giving an opening date.'},
}}});
assert.deepEqual(question.text(), [[
  ['h2', 'When did the bridge open?'],
  ['p', 'Check the original local register.'],
  ['p', 'The register mentions the bridge without giving an opening date.'],
  ['p', 'Die gemessenen Positionen lagen bei 4 und 8 mm.'],
  ['p', 'Aus früheren Bewertungen sind noch Punkte offen. Die vorhandenen Belege reichen noch nicht für eine belastbare Schlussfolgerung. Check the register against the dated edition.'],
]]);
assert.equal(question.notice.textContent, 'Ein Teil der Forschung ist in dieser Übersicht nicht verfügbar.');
question.receive({structuredContent: {
  view: 'question', record_id: root, source: 'codex_archive_receipts', limited_coverage: true,
  coverage_reasons: ['codex_receipts_only'],
  records: [
    {record_id: root, title: 'Wie stark driftet der Detektor?', kind: 'question'},
    {record_id: related, title: 'Erste Messung', kind: 'occurrence'},
  ],
}, _meta: {'naome/question-content': {
  [root]: {summary: 'Wir vergleichen zwei Positionen.'},
  [related]: {measurement: {positions: ['4', '8'], unit: 'mm'}},
}}});
assert.deepEqual(question.text(), [[
  ['h2', 'Wie stark driftet der Detektor?'],
  ['p', 'Wir vergleichen zwei Positionen.'],
  ['p', 'Die gemessenen Positionen lagen bei 4 und 8 mm.'],
]]);
assert.equal(question.notice.textContent, 'Die Übersicht enthält direkt verknüpfte Forschung, die über Codex gespeichert wurde.');

question.deliver({id: 2, method: 'ui/resource-teardown'});
assert.equal(question.results.hidden, true);
assert.equal(question.records.children.length, 0);
assert.equal(question.messages.at(-1).id, 2);
assert.equal(view.messages.concat(question.messages).some(message => message.method === 'tools/call'), false);
console.log('Verified prose-only cards, exact measurements, meaningful uncertainty, and no technical metadata in the rendered view.');
