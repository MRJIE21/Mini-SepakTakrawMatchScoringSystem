/* 前端规则引擎测试：node tests/client_rules.test.mjs（或 npm run test:client）。
   覆盖 15/11 分制边界、决胜局、预设一致性与逐分回放。 */
import assert from 'node:assert/strict';
import { DEFAULT_RULES, RULE_PRESETS, normalizeRules, normalizeSet, ruleForSet, setsToWin,
  winner, legalScore, rulesSummary, sameRules } from '../web/js/teamRules.js';
import { replay, summarize, addPoint, undoEvent, matchWinnerFromSets } from '../web/js/scoring.js';

let passed = 0;
function test(name, fn) {
  try { fn(); passed += 1; console.log(`ok - ${name}`); }
  catch (error) { console.error(`FAIL - ${name}\n${error.stack}`); process.exitCode = 1; }
}

const rule11 = { mode: 'target', target_points: 11, win_by: 1, point_cap: 11 };
const rules11 = normalizeRules({ schema_version: 1, max_sets: 3, regular: rule11, deciding: null });
const rule15 = DEFAULT_RULES.regular;

test('默认规则为三局两胜 15 分直接获胜', () => {
  assert.equal(setsToWin(DEFAULT_RULES), 2);
  assert.equal(winner(15, 14, rule15), 'home');
  assert.equal(legalScore(15, 14, rule15), true);
  assert.equal(legalScore(16, 14, rule15), false);
});

test('11 分直接获胜边界', () => {
  assert.equal(winner(11, 10, rule11), 'home');
  assert.equal(winner(10, 11, rule11), 'away');
  assert.equal(winner(10, 10, rule11), null);
  assert.equal(legalScore(11, 10, rule11), true);
  assert.equal(legalScore(10, 9, rule11), true);
  assert.equal(legalScore(12, 10, rule11), false);
  assert.equal(legalScore(11, 11, rule11), false);
  assert.equal(legalScore(12, 11, rule11), false);
});

test('11 分领先两分 13 封顶', () => {
  const rule = normalizeSet({ mode: 'target', target_points: 11, win_by: 2, point_cap: 13 });
  assert.equal(winner(11, 9, rule), 'home');
  assert.equal(winner(11, 10, rule), null);
  assert.equal(winner(12, 10, rule), 'home');
  assert.equal(winner(13, 12, rule), 'home');
  assert.equal(legalScore(13, 12, rule), true);
  assert.equal(legalScore(14, 12, rule), false);
});

test('决胜局可单独采用 11 分', () => {
  const rules = normalizeRules({ schema_version: 1, max_sets: 3, regular: rule15, deciding: rule11 });
  assert.deepEqual(ruleForSet(rules, 1), rule15);
  assert.deepEqual(ruleForSet(rules, 2), rule15);
  assert.deepEqual(ruleForSet(rules, 3), rule11);
  assert.equal(winner(11, 9, ruleForSet(rules, 3)), 'home');
  assert.equal(winner(11, 9, ruleForSet(rules, 1)), null);
});

test('预设全部合法且包含 11 分直接获胜', () => {
  for (const [name, preset] of RULE_PRESETS) {
    assert.deepEqual(normalizeSet(preset), preset, `预设 ${name} 应通过校验`);
  }
  assert.deepEqual(RULE_PRESETS[0][1], rule15);
  assert.deepEqual(RULE_PRESETS[4][1], rule11);
  assert.equal(RULE_PRESETS[2][1].mode, 'fixed_deuce');
});

test('11 分制逐分回放：11:9 结束一局，两局结束比赛', () => {
  const events = [];
  const push = (side) => {
    const state = summarize(events, rules11);
    const event = addPoint(events, side, state);
    assert.ok(event, `第${events.length + 1}分应可记录`);
    events.push(event);
  };
  for (let i = 0; i < 9; i++) push('home');
  for (let i = 0; i < 9; i++) push('away');
  push('home'); push('home'); // 11:9
  let state = summarize(events, rules11);
  assert.equal(state.sets.length, 1);
  assert.equal(state.sets[0].winner_side, 'home');
  assert.equal(state.currentSet, 2);
  assert.equal(state.matchOver, false);
  for (let i = 0; i < 8; i++) push('away');
  for (let i = 0; i < 11; i++) push('home'); // 第二局 11:8
  state = summarize(events, rules11);
  assert.equal(state.matchOver, true);
  assert.equal(matchWinnerFromSets(state.sets, rules11), 'home');
  assert.equal(addPoint(events, 'home', state), null);
  assert.deepEqual(state.errors, []);
});

test('11 分制下局结束后自动进入下一局，过程事件不能超分', () => {
  const events = [];
  for (let i = 0; i < 11; i++) events.push(addPoint(events, 'home', summarize(events, rules11)));
  const state = summarize(events, rules11);
  assert.equal(state.sets[0].home_points, 11);
  assert.equal(state.currentSet, 2);
  const next = addPoint(events, 'home', state);
  assert.equal(next.set_no, 2);
  // 手工构造第 1 局第 12 分事件：回放必须判为非法
  const bad = [...events, { seq: 12, kind: 'score', set_no: 1, side: 'home', home_after: 12, away_after: 0 }];
  assert.ok(replay(bad, rules11).errors.length > 0);
});

test('撤回恢复比分并可继续记录', () => {
  const events = [];
  for (let i = 0; i < 10; i++) events.push(addPoint(events, 'home', summarize(events, rules11)));
  const undo = undoEvent(events);
  assert.ok(undo);
  events.push(undo);
  const state = summarize(events, rules11);
  assert.deepEqual(state.liveScore, [9, 0]);
  assert.ok(addPoint(events, 'home', state));
});

test('规则摘要与一致性比较', () => {
  assert.match(rulesSummary(rules11), /11分/);
  assert.equal(sameRules(rules11, normalizeRules(JSON.parse(JSON.stringify(rules11)))), true);
  assert.equal(sameRules(rules11, DEFAULT_RULES), false);
});

test('非法参数被拒绝', () => {
  assert.throws(() => normalizeSet({ mode: 'target', target_points: 1, win_by: 1, point_cap: 1 }));
  assert.throws(() => normalizeRules({ ...rules11, max_sets: 4 }));
  assert.throws(() => normalizeSet({ mode: 'target', target_points: 11, win_by: 3, point_cap: 11 }));
});

console.log(`\n${passed} 项通过${process.exitCode ? '，存在失败' : ''}`);