import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const html = execFileSync(python, ['-B', '-X', 'utf8', '-c', 'from card_resource import card_html; print(card_html())'],
  {cwd: new URL('../plugin/', import.meta.url), encoding: 'utf8'});
const {protocol_version: version} = JSON.parse(readFileSync(new URL('../plugin/protocol-release.json', import.meta.url), 'utf8'));
const manifest = JSON.parse(readFileSync(new URL('../plugin/plugin.json', import.meta.url), 'utf8'));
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
  assert.equal(messages[0].params.appInfo.version, manifest.version);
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

function resultCard(category, detail, title = 'Aufzeichnung nach dem Neustart') {
  return {structuredContent: {record_id: root, category, title},
    _meta: {'naome/research-block': {record_id: root, ...detail}}};
}

const outcomes = widget('de-DE');
const finding = {
  summary: 'Die Aufzeichnung wurde geprüft.',
  basis: 'Alle 15 Werkzeuge waren aktiv. Keine Hooks wurden registriert.',
  limits: 'Ein einzelnes Gerät.', next_check: 'Auf einem zweiten Gerät prüfen.',
};
for (const [outcome, label] of Object.entries({
  supported: 'Bestätigt', refuted: 'Widerlegt', inconclusive: 'Noch offen', descriptive: 'Neue Erkenntnis',
})) {
  outcomes.receive(resultCard('result', {...finding, outcome, change: 'Erstmals auch nach einem Neustart getestet.'}));
  const text = outcomes.records.textContent;
  assert.ok(text.startsWith(label), text);
  for (const part of Object.values(finding)) assert.ok(text.includes(part), part);
  assert.ok(text.includes('Erstmals auch nach einem Neustart getestet.'));
  assert.ok(text.indexOf(finding.summary) < text.indexOf(finding.basis));
  assert.ok(text.indexOf(finding.basis) < text.indexOf(finding.limits));
}
outcomes.receive(resultCard('observation', {summary: 'Der Sensor meldet 4 mm.'}, 'Verschiebung'));
assert.match(outcomes.records.textContent, /^Beobachtung/);
assert.doesNotMatch(outcomes.records.textContent, /Bestätigt|Erkenntnis|Widerlegt/);
outcomes.receive(resultCard('result', {...finding, outcome: 'supported', review: {state: 'needs_review'}}));
assert.doesNotMatch(outcomes.records.textContent, /Bestätigt/);
assert.match(outcomes.records.textContent, /prüfen|Prüfung/);

const reading = {
  previous: {positions: ['0', '4'], unit: 'mm'}, current: {positions: ['0', '2'], unit: 'mm'},
  threshold: '3', reasons: ['Bei der Kalibrierung gab es einen Fehler.'],
};
function elements(node, tag) {
  return [node, ...node.children.flatMap(child => elements(child, tag))].filter(child => child.tagName === tag);
}
const checked = {summary: 'The final reading minus the initial reading exceeds 3 mm.',
  review: {state: 'refuted_by_reading', notices: [related]}, reading_check: reading};
outcomes.receive(resultCard('claim', checked, 'Instrument A'));
assert.match(outcomes.records.textContent, /^Korrigiert.*nicht überschritten/);
assert.match(elements(outcomes.records, 'del')[0].textContent, /4 mm/);
assert.ok(elements(outcomes.records, 'strong').some(node => node.textContent.includes('2 mm')));
assert.ok(outcomes.records.textContent.includes('3 mm'));
assert.ok(outcomes.records.textContent.includes(reading.reasons[0]));
assert.doesNotMatch(outcomes.records.textContent, /exceeds|1:0:|refuted_by_reading/);
outcomes.receive(resultCard('claim', {...checked, review: {state: 'needs_review'},
  reading_check: {threshold: '3', unit: 'mm', objections: ['Der Prüfbericht betrifft ein anderes Gerät.']}}, 'Instrument A'));
assert.match(outcomes.records.textContent, /^Offener Widerspruch/);
assert.match(outcomes.records.textContent, /3 mm/);
assert.match(outcomes.records.textContent, /anderes Gerät/);
assert.doesNotMatch(outcomes.records.textContent, /Bestätigt|Korrigiert|Widerlegt|exceeds/);
assert.equal(elements(outcomes.records, 'del').length, 0);

// Changing only the rationale, a status or a reading must alter the visible answer.
const visible = (category, detail) => {
  outcomes.receive(resultCard(category, detail));
  return outcomes.records.textContent;
};
const same = {...finding, outcome: 'supported'};
for (const [outcome, reason] of [['refuted', 'Die Messung widerspricht'], ['inconclusive', 'ließ sich'],
                                 ['supported', 'Die Messung bestätigt']]) {
  const flagged = visible('result', {...same, review: {state: 'needs_review', failed_checks: [{outcome}]}});
  assert.ok(flagged.includes(reason));
  assert.doesNotMatch(flagged, /Bestätigt|Widerlegt/);
}
assert.match(visible('result', {...same, review: {state: 'incomplete', check_pending: true}}), /noch geprüft/);
assert.match(visible('result', {...same, review: {state: 'needs_review', conflicting_assessment: 'hidden'}}),
             /Die zitierte Prüfung belegt das Autorenurteil nicht/);
assert.notEqual(visible('result', same), visible('result', {...same, basis: 'Nur zwölf Werkzeuge waren aktiv.'}));
assert.notEqual(visible('result', same), visible('result', {...same, outcome: 'refuted'}));
assert.match(visible('result', {...same, superseded: true}), /^Frühere Fassung.*neuere Fassung/);
assert.match(visible('result', {...same, previous_summary: 'Der erste Lauf scheiterte.'}),
  /Frühere Schlussfolgerung Der erste Lauf scheiterte/);
assert.match(visible('result', {...finding, outcome: 'descriptive'}), /^Erkenntnis ·/);
assert.match(visible('result', {summary: 'Vier Werte.', outcome: 'unexpected'}), /^Ergebnis ·/);
assert.match(visible('result', {...same, failed: true}), /^Fehlversuch/);
const partial = visible('result', {...same, review: {state: 'incomplete', limited_coverage: true}});
assert.match(partial, /^Prüfung offen.*Belege/);
assert.doesNotMatch(partial, /Bestätigt|Korrektur/);
assert.match(visible('correction', {summary: 'Die Uhr ging nach.', affected_summary: 'Der Lauf dauerte eine Minute.'}),
  /^Korrekturhinweis.*Betroffene Aussage Der Lauf dauerte eine Minute/);
assert.equal(elements(outcomes.records, 'del').length, 0);
const conflict = visible('claim', {...checked, review: {state: 'needs_review'}, reading_check: {
  conflict: true, threshold: '3', unit: 'mm', alternatives: [reading.previous, reading.current]}});
assert.match(conflict, /Strittige Messwerte 4 mm · 2 mm/);
assert.doesNotMatch(conflict, /Korrigierter Wert|exceeds/);
assert.match(visible('claim', {...checked, reading_check: {...reading, conflict: true}}), /^Offener Widerspruch/);
assert.equal(elements(outcomes.records, 'del').length, 0);
const equal = visible('claim', {...checked, reading_check: {...reading, current: {positions: ['100', '103'], unit: 'mm'}}});
assert.match(equal, /3 mm nicht überschritten/);
assert.match(equal, /Positionen bei 100 mm und 103 mm/);
assert.doesNotMatch(equal, /unter dem Grenzwert/);
assert.match(visible('claim', {...checked, review: {state: 'supported_by_reading'},
  reading_check: {...reading, current: {positions: ['0', '6'], unit: 'mm'}}}), /^Korrigiert.*3 mm überschritten.*weiterhin/);
const largeCount = {quantity: 'Zähler', value: '9007199254740993', unit: 'Takte'};
visible('claim', {...checked, reading_check: {previous: largeCount, current: {...largeCount, value: '9007199254740992'}}});
assert.equal(elements(outcomes.records, 'del')[0].textContent, '9007199254740993 Takte');
assert.equal(elements(outcomes.records, 'strong')[0].textContent, '9007199254740992 Takte');
const clean = visible('result', {...same, basis: 'Zwei Messungen ' + head + ' in /tmp/private.csv',
  change: 'Erneut geprüft ' + root, next_check: 'Wiederholen needs_review.'});
assert.match(clean, /Zwei Messungen/);
assert.doesNotMatch(clean, /1:[012]:|private|needs_review/);
outcomes.deliver({method: 'ui/notifications/host-context-changed', params: {locale: 'en-US'}});
assert.match(outcomes.records.textContent, /^Confirmed ·/);
assert.match(outcomes.records.textContent, /Basis for the assessment/);
assert.match(visible('result', {...same, outcome: 'refuted'}), /^Refuted ·/);
assert.match(visible('claim', checked), /^Corrected · The 3 mm limit was not exceeded/);
assert.match(visible('claim', {assessment: {reported_standing: 'conflict'}}), /^Open conflict ·/);
assert.match(visible('result', {...same, outcome: 'inconclusive'}), /^Still open ·/);
assert.match(visible('observation', {summary: 'The dial read 4 mm.'}), /^Observation ·/);
assert.match(visible('result', {...same, outcome: 'descriptive', change: 'The first post-restart check.'}), /^New finding ·/);

const view = widget();
const recording = widget();
for (const locale of ['en-GB', 'de-DE']) {
  const card = widget(locale);
  for (const state of ['protocol_mismatch', 'archive_unsupported']) {
    card.receive({structuredContent: {view: 'recording', project: null, lab: null, recording: state}});
    assert.ok(card.records.textContent.includes(`Protocol ${version}.`), card.records.textContent);
    if (state === 'protocol_mismatch') assert.match(card.records.textContent, /queue|Warteschlange/);
  }
}
for (const [state, message] of [
  ['setup_approved', 'This workspace is approved. Local storage is prepared when you request recording or delivery.'],
  ['paused', 'Research recording and delivery are paused in local settings.'],
  ['read_only', 'This task is read-only. Research recording is paused.'],
]) {
  recording.receive({structuredContent: {view: 'recording', project: null, lab: null, recording: state}});
  assert.deepEqual(recording.text(), [[['h2', 'Research recording'], ['p', message]]]);
}
recording.receive({structuredContent: {
  view: 'recording', project: 'field-study', lab: 'trial', recording: 'ready',
}});
assert.deepEqual(recording.text(), [[
  ['h2', 'Research recording'], ['p', 'Project field-study · Lab trial'], ['p', 'The agent can save selected research in this lab.'],
]]);
recording.receive({structuredContent: {
  view: 'recording', project: 'field-study', lab: 'trial', recording: 'manual_only',
}});
assert.deepEqual(recording.text(), [[
  ['h2', 'Research recording'], ['p', 'Project field-study · Lab trial'],
  ['p', 'Automatic research is off. You can still ask the agent to save specific findings.'],
]]);
recording.receive({structuredContent: {
  view: 'recording', project: 'field-study', lab: null, recording: 'lab_unselected',
}});
assert.deepEqual(recording.text(), [[
  ['h2', 'Research recording'], ['p', 'Project field-study'], ['p', 'Choose a lab before collecting evidence.'],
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
  {record_id: related, title: 'An earlier result', preview: 'A readable summary.'},
]}, _meta: {
  'naome/research-details': {[root]: {summary: 'The full saved result.', review: {state: 'refuted_by_reading'}}},
}});
assert.deepEqual(view.text(), [
  [['h2', 'Widerlegt · Latest result'], ['p', 'Geprüfte Aussage The full saved result.'],
    ['p', 'Der vorliegende Messwert widerspricht dieser Aussage.']],
  [['h2', 'An earlier result'], ['p', 'A readable summary.']],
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
], [
  ['h2', 'Noch offen'],
  ['p', 'Die neue Bewertung lässt die Aussage offen.'],
  ['p', 'Aus früheren Bewertungen sind noch Punkte offen. Die vorhandenen Belege reichen noch nicht für eine belastbare Schlussfolgerung. Check the register against the dated edition.'],
], [
  ['h2', 'Ergebnis'],
  ['p', 'The register mentions the bridge without giving an opening date.'],
], [
  ['h2', 'Beobachtung'],
  ['p', 'Die gemessenen Positionen lagen bei 4 und 8 mm.'],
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
], [
  ['h2', 'Beobachtung'],
  ['p', 'Die gemessenen Positionen lagen bei 4 und 8 mm.'],
]]);
assert.equal(question.notice.textContent, 'Die Übersicht enthält direkt verknüpfte Forschung, die über Codex gespeichert wurde.');

const methods = widget();
const judgment = constructor => ({status: 'issued', calculation: {value: {type: 'term', args: [], constructor}}});
methods.receive({structuredContent: {record_id: root, title: 'Calibration'},
  _meta: {'naome/research-block': {record_id: root,
    summary: 'The [survey](file:///home/research/private.json) measured 1/2 m/s. (/tmp/input.tsv) "C:\\lab\\data.csv"'}}});
assert.deepEqual(methods.text(), [[['h2', 'Calibration'], ['p', 'The survey measured 1/2 m/s.']]]);
methods.receive({structuredContent: {record_id: root, title: 'Archived report'},
  _meta: {'naome/research-block': {record_id: root, assessment: {
    report_unavailable: true, reported_standing: 'supported',
  }}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Still open · Archived report'], ['p', 'Check the original assessment before using this result.'],
]]);
methods.receive({structuredContent: {record_id: root, title: 'Original report'},
  _meta: {'naome/research-block': {record_id: root, assessment: {
    assessment_status: 'native', reported_standing: 'supported', visible_reassessments: [related],
  }}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Earlier assessment · Original report'], ['p', 'The assessment supports the claim.'],
  ['p', 'This is an earlier assessment. A later one is available.'],
]]);
methods.receive({structuredContent: {hits: [{subject: 'Token use', snippet: 'The increase exceeded ten tokens.',
  assessment_history: {limited_coverage: true, records: [
    {kind: 'assessment', record_id: root, reported_standing: 'supported', visible_reassessments: [related]},
    {kind: 'assessment', record_id: related, reported_standing: 'refuted', reassessed_from: root},
    {kind: 'assessment', record_id: next, reported_standing: 'supported', reassessment_omitted: true},
  ]}}]}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Refuted · Token use'], ['p', 'Claim assessed The increase exceeded ten tokens.'],
  ['p', 'The revised assessment contradicts the claim.'], ['p', 'Some of the assessment history may be missing.'],
]]);
methods.receive({structuredContent: {
  view: 'question', record_id: root, head,
  records: [
    {record_id: root, kind: 'question', title: 'Does the change save tokens?'},
    {record_id: related, kind: 'claim', text: 'improved'},
    {record_id: id('a'), kind: 'assessment', reported_standing: 'unresolved', visible_reassessments: [next],
      open_tasks: [{key: {code: 'check'}, message: 'Obsolete check.'}]},
    {record_id: next, kind: 'assessment', reassessed_from: id('a'), assessment_scope: {target: related},
      judgment: judgment('supported'), interpretations: {both: judgment('refuted')},
      open_tasks: [{key: {code: 'compare-interpretations'}, message: 'internal_id'}]},
    {record_id: id('b'), kind: 'occurrence'},
  ],
}, _meta: {'naome/question-content': {
  [related]: {summary: 'The change saves tokens. ' + root + ' /Users/private/lab/input.json'},
  [id('b')]: {measurement: {quantity: 'saving', value: '1/3', unit: 'ms'}},
}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Does the change save tokens?'],
], [
  ['h2', 'Open conflict'],
  ['p', 'Claim assessed The change saves tokens.'],
  ['p', 'The revised assessment supports the claim. The interpretation “both” contradicts the claim.'],
  ['p', 'Still to check. The methods gave different answers. Check why they disagree.'],
], [
  ['h2', 'Observation'],
  ['p', 'The measured saving was 1/3 ms.'],
]]);
methods.receive({structuredContent: {record_id: root, title: 'Latency', summary: 'No raw codes.'},
  _meta: {'naome/research-block': {record_id: root, summary: 'The comparison used a fixed budget.',
    comparison: {criterion_met: false, tested: 2, registered: 2, observations: 4, use_range: 'Synthetic data only.'},
    limits: 'One trial.', next_check: 'Repeat on a different workload.'}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Latency'], ['p', 'The comparison used a fixed budget.'], ['p', 'The registered criterion was missed.'],
  ['p', 'The study recorded 4 observations across 2 of 2 registered tasks.'],
  ['p', 'Synthetic data only.'], ['p', 'Limitation One trial.'], ['p', 'Next check Repeat on a different workload.'],
]]);
methods.receive({structuredContent: {record_id: root, title: 'Reachability'},
  _meta: {'naome/research-block': {record_id: root, assessment: {
    reported_standing: 'supported', synthesis: {calculation: judgment('unresolved').calculation},
    open_tasks: [{key: {code: 'machine_transition_limit'}, message: 'machine_transition_limit'}],
  }}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Still open · Reachability'],
  ['p', 'The assessment supports the claim. The combined assessment leaves the claim open.'],
  ['p', 'Still to check. The calculation stopped at its step limit.'],
]]);
methods.receive({structuredContent: {record_id: root, title: 'Token use'},
  _meta: {'naome/research-block': {record_id: root, review: {state: 'needs_review'},
    benchmark: {conditions: ['Base', 'Trial'], metrics: [{quantity: 'Input', unit: 'tokens', values: ['12', '10']}],
      limits: 'Only one pair.'}}}});
assert.deepEqual(methods.text(), [[
  ['h2', 'Review needed'], ['p', 'A correction may affect this result. Check it before reuse.'],
  ['p', 'Previous statement Token use'], ['p', 'Input · Base 12 tokens · Trial 10 tokens.'],
  ['p', 'Limitation Only one pair.'],
]]);

question.deliver({id: 2, method: 'ui/resource-teardown'});
assert.equal(question.results.hidden, true);
assert.equal(question.records.children.length, 0);
assert.equal(question.messages.at(-1).id, 2);
assert.equal(view.messages.concat(question.messages).some(message => message.method === 'tools/call'), false);
console.log('Verified prose-only cards, exact measurements, meaningful uncertainty, and no technical metadata in the rendered view.');
