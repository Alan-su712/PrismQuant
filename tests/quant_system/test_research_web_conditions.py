"""执行实际页面函数，所有读取与写入均由内存应答。"""
import subprocess

import pytest


@pytest.mark.parametrize("part", ["dispatcher", "shadow", "footprint", "basket"])
def test_displayed_evidence_is_required(part):
    probe = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const file = name => fs.readFileSync('quant_system/dashboard/' + name + '.js', 'utf8');
const js = file('research_os'), panels = file('app_panels'), writes = [], errors = [], badge = {};
const take = (src,a,b) => {
  const i=src.indexOf(a), j=src.indexOf(b,i+1);
  assert.ok(i>=0 && j>i);
  return src.slice(i,j);
};
const state = {market:'crypto',interval:'1h',dispatcherStatus:{
  config:{use_llm:false},config_valid:true,config_revision:'e'.repeat(32)},
  shadowStatus:{active:true,state_current:true,deployment_id:'test',state_generation:9}};
const ctx = {
  _ROS:state,_L:x=>x,loc:x=>x,_setStatusBanner:(a,b)=>errors.push(b),_predArbScanning:false,
  _renderAutopilotPill:()=>'',fmtCompactUsd:String,escapeHtml:String,localizeBackendText:String,
  document:{getElementById:id=>id==='rosFpSourceBadge'?badge:null},
  rosRefreshAiDispatcherStatus:async()=>{},rosRefreshShadowStatus:async()=>{},
  _rosPost:async(path,body)=>{writes.push(body);return {ok:false,error:'需重新确认',code:'STALE_STATE'};}
};
ctx.window = ctx;
vm.runInNewContext(
  take(js,'window.rosRunAiDispatcherNow =','window.rosToggleAiDispatcherAuto =') +
  take(js,'window.rosDeployChampionToShadow =','window.rosRunCrossMarketBlindTest =') +
  take(js,'window.rosRunShadowParityAudit =','window.rosMaintainWarehouse =') +
  take(js,'function renderRosFootprint(data)', 'const vm = data.va_migration') + '}\n' +
  take(panels,'function _renderPredictionArbRadar(d)','function _renderRouteAPanel(d)'),ctx);
async function test(part) {
  if (part==='dispatcher') {
    await ctx.rosRunAiDispatcherNow();
    await ctx.rosUpdateAiDispatcherConfig({auto_enabled:false});
    assert.equal(writes[0].use_llm,false);
    assert.equal(writes[0].force_sync,false);
    for (const w of writes) assert.equal(w.expected_revision,state.dispatcherStatus.config_revision);
    state.dispatcherStatus.config_valid=false;
    await ctx.rosRunAiDispatcherNow();
    await ctx.rosUpdateAiDispatcherConfig({auto_enabled:true});
    assert.equal(writes.length,2);
    assert.ok(errors.length>=2);
  } else if (part==='shadow') {
    for (const action of ['rosToggleShadowPaper','rosPromoteShadowCandidate','rosStepShadowPaper','rosRunShadowParityAudit'])
      await ctx[action]();
    assert.equal(writes.length,4);
    for (const w of writes) {
      assert.equal(w.expected.deployment_id,'test');
      assert.equal(w.expected.state_generation,9);
    }
    state.shadowStatus.state_current=false;
    await ctx.rosToggleShadowPaper();
    assert.equal(writes.length,4);
    assert.ok(errors.length>=4);
  } else if (part==='footprint') {
    for(const [kind,title] of [['minute_estimate','分钟估算'],['aggregate_trade','聚合成交'],['trade','逐笔成交'],
                               ['offline_benchmark','合成'],['unverified','未核实']]){
      ctx.renderRosFootprint({ok:true, data_kind:kind, venue:'demo', source:'test', tick_count:5,is_real_ticks:true});
      assert.ok(badge.textContent.includes(title));
      if(kind!=='trade') assert.ok(!badge.className.includes('is-live'));
    }
  } else {
    const row={executable:true,observe_only:true,all_legs_clob_verified:true,hypothetical_roi_pct:2.56,
               hypothetical_payout_per_unit:0,guaranteed_roi_pct:null,guaranteed_payout_per_unit:null};
    const html=ctx._renderPredictionArbRadar({arb_scan:{ok:true,observe_only:true,opportunities:[row]}});
    assert.ok(html.includes('2.56%') && html.includes('$0.00') && html.includes('仅观察'));
    assert.doesNotMatch(html,/保底|锁定套利|executePredArbBasket|真套利|无风险/);
  }
}
test(process.argv[2]).catch(e=>{console.error(e.name,e.message.slice(0,70));process.exitCode=1;});
"""
    result = subprocess.run(["node", "-", part], input=probe, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr[:140]
