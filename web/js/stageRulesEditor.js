/* Stage-owned rules: whole-stage override plus finals-role rules inside brackets.
   只影响未开始场次；已领取/已有成绩的场次保持冻结时的规则。 */
import { h, field, selectInput, numberInput, formDialog, toast } from './ui.js';
import { DEFAULT_RULES, normalizeRules, rulesSummary } from './teamRules.js';
import { createSetEditor } from './teamRulesEditor.js';

export const FINALS_SCOPE_NAMES = { final: '冠亚军决赛', bronze: '三四名决赛', semifinal: '半决赛', consolation: '5—8 名决赛' };
const ELEVEN_DIRECT = Object.freeze({ schema_version: 1, max_sets: 3,
  regular: Object.freeze({ mode: 'target', target_points: 11, win_by: 1, point_cap: 11 }), deciding: null });

export function stageRulesText(stage) {
  const config = stage?.params?.team_rules;
  if (!config || (config.override == null && config.finals == null)) return '继承赛事规则';
  const parts = [];
  if (config.override != null) parts.push(`本阶段：${rulesSummary(config.override)}`);
  if (config.finals != null) {
    const scope = (config.finals.scope || []).map(key => FINALS_SCOPE_NAMES[key] || key).join('、');
    parts.push(`决赛场次（${scope}）：${rulesSummary(config.finals.rules)}`);
  }
  return parts.join('；') || '继承赛事规则';
}

function validateStageRules(data, stageId) {
  if (!data || data.stage_id !== stageId || !Number.isInteger(data.revision) || data.revision < 1
      || !Number.isInteger(data.future_matches) || !Number.isInteger(data.frozen_matches)
      || typeof data.event_rules_summary !== 'string') throw new Error('阶段规则读取不完整，请重新核对');
  if (data.override != null) normalizeRules(data.override);
  if (data.finals != null) {
    normalizeRules(data.finals.rules);
    if (!Array.isArray(data.finals.scope) || !data.finals.scope.length) throw new Error('决赛适用范围读取不完整');
  }
  if (data.event_rules) normalizeRules(data.event_rules);
  return data;
}

export async function openStageRules({ stage, client, isCurrent, onSaved }) {
  let data;
  try { data = validateStageRules(await client.get(`/api/schedule-stages/${stage.id}/team-rules`), stage.id); }
  catch (e) { toast(e.message, 'error'); return; }
  if (!isCurrent()) return;
  const supportsFinals = ['single_elim', 'double_elim', 'placement'].includes(data.stage_kind);
  const track = control => control;
  const resetInput = (control, value = '') => {
    if (['radio', 'checkbox'].includes(control.type)) control.checked = !!value;
    else control.value = value ?? '';
  };
  let draw = () => {};

  function rulesBlock(idPrefix, initial) {
    const maximum = selectInput([['1', '一局一胜'], ['3', '三局两胜'], ['5', '五局三胜'], ['custom', '自定义局制']], '3', { 'aria-label': '比赛局制' });
    const custom = numberInput(7, { min: 1, max: 9, step: 2, 'aria-label': '自定义最多局数' });
    const customWrap = field('最多局数（奇数 1—9）', custom);
    const regular = createSetEditor('普通局', { track, resetInput, idPrefix: `${idPrefix}-regular`, onChange: () => draw() });
    const inherit = h('input', { type: 'checkbox', checked: true, 'aria-label': '决胜局沿用普通局' });
    const deciding = createSetEditor('决胜局', { track, resetInput, idPrefix: `${idPrefix}-deciding`, onChange: () => draw(), showHeading: false });
    const preview = h('p.small.muted', { role: 'status' });
    const root = h('fieldset.stage-rules-block',
      h('div.team-rules-grid', h('div.field', maximum), customWrap),
      regular.root,
      h('div.team-rules-inherit', h('div', h('h4', '决胜局')), h('label.team-rules-inherit-control', inherit, '沿用普通局')),
      deciding.root, preview);
    function value() {
      return normalizeRules({ schema_version: 1,
        max_sets: maximum.value === 'custom' ? Number(custom.value) : Number(maximum.value),
        regular: regular.value(), deciding: inherit.checked ? null : deciding.value() });
    }
    function fill(rules) {
      rules = normalizeRules(rules);
      maximum.value = [1, 3, 5].includes(rules.max_sets) ? String(rules.max_sets) : 'custom';
      custom.value = [1, 3, 5].includes(rules.max_sets) ? 7 : rules.max_sets;
      inherit.checked = rules.deciding === null;
      regular.fill(rules.regular); deciding.fill(rules.deciding || rules.regular);
    }
    function blockDraw() {
      customWrap.classList.toggle('hidden', maximum.value !== 'custom');
      deciding.root.disabled = inherit.checked;
      if (inherit.checked) { try { deciding.fill(regular.value()); } catch { /* 保留上一次有效参数 */ } }
      regular.draw(); deciding.draw();
      try { preview.textContent = rulesSummary(value()); }
      catch { preview.textContent = '请填写有效规则参数'; }
    }
    for (const control of [maximum, custom, inherit]) control.addEventListener('input', () => draw());
    fill(initial);
    return { root, value, fill, draw: blockDraw };
  }

  const mode = selectInput([['inherit', '继承赛事规则'], ['custom', '本阶段单独设置']], data.override != null ? 'custom' : 'inherit',
    { 'aria-label': '本阶段规则来源' });
  const stageBlock = rulesBlock(`stage-rules-${stage.id}-stage`, data.override || data.event_rules || DEFAULT_RULES);
  const finalsEnable = h('input', { type: 'checkbox', checked: data.finals != null, 'aria-label': '决赛场次单独设置规则' });
  const scopeInputs = Object.entries(FINALS_SCOPE_NAMES).map(([key, label]) => ({ key,
    input: h('input', { type: 'checkbox', checked: data.finals ? data.finals.scope.includes(key) : ['final', 'bronze'].includes(key), 'aria-label': label }) }));
  const finalsBlock = rulesBlock(`stage-rules-${stage.id}-finals`, data.finals?.rules || ELEVEN_DIRECT);
  const info = h('p.small.muted', `赛事统一规则：${data.event_rules_summary}。本阶段共 ${data.total_matches} 场比赛，`
    + `${data.frozen_matches} 场已开始或已有成绩（保持原规则），${data.future_matches} 场未开始（按下方设置执行）。`);
  const finalsHint = h('p.small.muted', '命中所选角色的场次优先使用决赛规则，其余场次使用本阶段规则或赛事规则。'
    + '若决赛是单独编排的阶段，直接用上方“本阶段单独设置”即可。');
  const stale = h('div.warn-box.hidden.mt', { role: 'alert' },
    h('div', '阶段规则已被其他操作更新，当前保存未生效。你的输入会保留。'),
    h('button.btn.mt', { onclick: async () => {
      try {
        const fresh = validateStageRules(await client.get(`/api/schedule-stages/${stage.id}/team-rules`), stage.id);
        if (!isCurrent()) return;
        data = fresh;
        info.textContent = `赛事统一规则：${fresh.event_rules_summary}。本阶段共 ${fresh.total_matches} 场比赛，`
          + `${fresh.frozen_matches} 场已开始或已有成绩（保持原规则），${fresh.future_matches} 场未开始（按下方设置执行）。`;
        stale.classList.add('hidden');
        toast('已读取最新阶段规则，请核对后再次保存', 'ok');
      } catch (e) { toast(e.message, 'error'); }
    } }, '重新读取最新规则'));
  const stageSection = h('section.team-rules-section',
    h('div.team-rules-section-head', h('h4', '本阶段比赛规则')),
    h('div.field', mode), stageBlock.root);
  const finalsSection = supportsFinals ? h('section.team-rules-section',
    h('div.team-rules-section-head', h('h4', '决赛场次单独规则')),
    h('label.team-rules-inherit-control', finalsEnable, '本阶段的决赛场次使用另一套规则'),
    h('div.schedule-pool-options', ...scopeInputs.map(({ key, input }) => h('label', input, FINALS_SCOPE_NAMES[key]))),
    finalsBlock.root, finalsHint) : null;
  draw = () => {
    stageBlock.root.disabled = mode.value !== 'custom';
    stageBlock.root.classList.toggle('hidden', mode.value !== 'custom');
    if (mode.value === 'custom') stageBlock.draw();
    if (finalsSection) {
      finalsSection.querySelectorAll('input,select,button').forEach(control => {
        if (control !== finalsEnable) control.disabled = !finalsEnable.checked;
      });
      finalsBlock.root.disabled = !finalsEnable.checked;
      if (finalsEnable.checked) finalsBlock.draw();
    }
  };
  mode.addEventListener('input', draw);
  finalsEnable.addEventListener('input', draw);
  for (const { input } of scopeInputs) input.addEventListener('input', draw);
  draw();
  formDialog({ title: `阶段比赛规则 · ${data.stage_name}`, width: 'min(720px,94vw)',
    sections: [{ body: h('div.stage-rules-editor', info, stageSection, finalsSection, stale) }],
    actions: [{ label: '保存阶段规则', primary: true, keepOpen: true, run: async ({ close }) => {
      if (!isCurrent()) throw new Error('页面已切换，请返回原项目核对');
      const override = mode.value === 'custom' ? stageBlock.value() : null;
      let finals = null;
      if (supportsFinals && finalsEnable.checked) {
        const scope = scopeInputs.filter(({ input }) => input.checked).map(({ key }) => key);
        if (!scope.length) throw new Error('请至少选择一种决赛场次（冠亚军决赛/三四名决赛/半决赛）');
        finals = { rules: finalsBlock.value(), scope };
      }
      try {
        const result = await client.put(`/api/schedule-stages/${stage.id}/team-rules`,
          { base_revision: data.revision, override, finals });
        stale.classList.add('hidden');
        close();
        if (isCurrent()) { toast(result.message || '阶段规则已保存', 'ok'); await onSaved?.(); }
      } catch (error) {
        if (error.code === 'stale_revision') {
          stale.classList.remove('hidden');
          stale.scrollIntoView({ block: 'nearest' });
          return;
        }
        throw error;
      }
    } }] });
}