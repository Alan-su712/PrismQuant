"""用内存页面、行情和交易应答运行真实终端脚本，禁止真实网络。"""

import subprocess

import pytest


@pytest.mark.parametrize("case", [
    "snapshot", "poll", "paper", "equity", "readonly", "perpetual", "switch",
    "late_order", "late_poll", "late_lock", "confirm", "mismatch", "unavailable",
    "ibkr", "contracts", "chart", "regular_chart", "bad_feed", "label_only",
    "live", "stale_reset", "stale_snapshot", "futu", "reference", "chart30",
    "price_notice", "wrong_fill", "wrong_side", "wrong_feed", "wrong_id", "wrong_venue", "halted",
    "blocked", "disabled", "revoked", "changed", "reprice", "lost_gate", "live_stock", "verified_fill",
])
def test_terminal_venue_routing(case):
    probe = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const test = process.argv[2], noop = () => {}, tick = () => new Promise(r => setImmediate(r));
const get = name => fs.readFileSync('quant_system/dashboard/' + name + '.js', 'utf8');
const requests = [], sockets = [], store = new Map(), elements = {};
function el(id) {
  if (/Canvas$/.test(id)) return null;
  if (!elements[id]) {
    let html = '';
    elements[id] = {
      value:'', dataset:{}, style:{}, classList:{toggle:noop, add:noop, remove:noop},
      closest:()=>null, addEventListener:noop, querySelector:()=>null,
      get innerHTML(){return html}, set innerHTML(v){html=v},
      get textContent(){return html}, set textContent(v){html=v},
    };
  }
  return elements[id];
}
class Socket {
  constructor(url) { sockets.push(this); this.url=url; }
  close(){this.closed=true}
}
let waitFor='', release, override;
const ctx = {
  document:{getElementById:el, querySelectorAll:()=>[], querySelector:()=>null,
    documentElement:{getAttribute:()=>''}, addEventListener:noop},
  addEventListener:noop, setInterval:noop, clearInterval:noop, clearTimeout:noop,
  requestAnimationFrame:noop, cancelAnimationFrame:noop, URLSearchParams, TextEncoder,
  crypto:require('node:crypto').webcrypto, WebSocket:Socket, navigator:{},
  localStorage:{getItem:k=>store.get(k), setItem:(k,v)=>store.set(k,v), removeItem:k=>store.delete(k)},
  async fetch(path, options) {
    assert(path.startsWith('/api/'));
    const [url,query] = path.split('?');
    const payload = options.body ? JSON.parse(options.body) : Object.fromEntries(new URLSearchParams(query));
    requests.push({url, payload});
    const {market,symbol,interval,mode} = payload;
    const venue = payload.venue || (market==='crypto'?'binance':'schwab');
    const product_type = payload.product_type || (market==='crypto'?'spot':'equity');
    const feed_source = market==='crypto'?venue+'_'+product_type+'_l2':
      ({schwab:'schwab_l1_live',ibkr:'ibkr_l1',moomoo:'moomoo_opend'})[venue];
    const info = {market,symbol,venue,product_type,feed_source};
    const book = {...info,healthy:true,realtime:true,quote_executable:true,market_session:'open',
      mid_price:123,ask:124,bid:122,asks:[{amount:2,price:124,total:null}],
      bids:[{amount:1,price:122,total:null}],depth_mode:market==='crypto'?'l2_book':'l1_nbbo',
      tape_mode:'unavailable', size_unit:venue==='okx'?'contracts':'base'};
    const candles=[{t:100,o:1,h:2,l:1,c:2,v:1}];
    const klines={...info,ok:true,interval,candles,feed_source:market==='crypto'?venue+'_'+product_type+'_klines':venue+'_broker_live'};
    const account={cash_available:400,open_orders:[],positions:[],fills:[]};
    const data={...info,ok:true,mode,interval,account,account_source:'paper',book,klines,candles,
      live_safety:{can_trade_live:true},result:{status:'SUBMITTED',order_id:'demo'}};
    if (url.endsWith('/klines')) data.feed_source=klines.feed_source;
    if (override) override(data);
    if (url.endsWith('/'+waitFor)) await new Promise(r=>{release=r});
    return {ok:true,status:200,json:async()=>data};
  },
};
ctx.window=ctx;
const source=get('trading_terminal').replace(/\}\)\(\);\s*$/, 'window.testState={s:_TT,poll:_pollBookAndTrades};})();');
vm.runInNewContext(source,ctx);
const {s,poll} = ctx.testState;
function open(venue, product_type, market='crypto') {
  ctx.initTradingTerminal({market,venue,product_type,forceMarket:true});
}
function check(req,venue,product) {
  assert.equal(req.payload.venue,venue,req.url);
  assert.equal(req.payload.product_type,product,req.url);
}
function fill() { el('ttAmountInput').value='1'; el('ttPriceInput').value='123'; }
function confirm() {
  el('ttLiveConfirmSymInput').value=s.symbol; el('ttLiveConfirmCheck').checked=true;
  return ctx.ttConfirmLiveSubmit();
}
const writes = () => requests.filter(r=>/\/(order|cancel|flatten|reset-paper)$/.test(r.url));
async function actions() {
  fill();
  await ctx.ttSubmitOrder(); await ctx.ttCancelOrder('1');
  await ctx.ttFlattenSymbol(); await ctx.ttResetPaperAccount();
}
(async()=>{
  if (test.startsWith('chart')||test==='regular_chart') {
    const src=get('kline_chart'), start=src.indexOf('function pqCreateTvDatafeed(');
    const make=vm.runInNewContext(src.slice(start,src.indexOf('window.pqChartEngine =',start))+'\npqCreateTvDatafeed',ctx);
    const terminal=test!=='regular_chart';
    const feed=make({market:'crypto',venue:'okx',...(terminal?{product_type:'perpetual'}:{})});
    if (test==='chart30') return assert.equal(feed.resolutionOf('30m'),'30');
    let rows;
    const load=()=>feed.getBars({ticker:'BTCUSDT'},'1',{firstDataRequest:true},b=>{rows=b},e=>assert.fail(e));
    await load(); assert.equal(rows.length,1);
    assert.equal(requests[0].url,terminal?'/api/terminal/klines':'/api/market/klines');
    if(terminal) {
      check(requests[0],'okx','perpetual');
      override=d=>{d.klines.venue='binance'};
      await load(); assert.equal(rows.length,0);
    }
    return;
  }
  if (test==='mismatch') override=d=>{d.book.venue='ibkr'; d.klines.product_type='perpetual'};
  if (test==='bad_feed') override=d=>{d.feed_source=d.book.feed_source='binance_perpetual_l2'};
  if (test==='reference') override=d=>{d.feed_source=d.book.feed_source='schwab_l1_reference'; d.book.realtime=false};
  if (test==='stale_snapshot') waitFor='snapshot';
  if (test==='unavailable') override=d=>{d.book.healthy=false;d.book.depth_mode='unavailable';d.klines.candles=[]};
  const equityOrder=['price_notice','wrong_fill','wrong_side','wrong_feed','wrong_id','wrong_venue','halted',
    'blocked','disabled','revoked','changed','reprice','lost_gate','live_stock','verified_fill'].includes(test);
  if (test==='halted') override=d=>{d.book.market_session='closed';d.book.security_status='Halted'};
  if (test==='blocked') override=d=>{d.live_safety.can_trade_live=false};
  if (test==='disabled') override=d=>{d.book.quote_executable=false};
  if (equityOrder) open('schwab','equity','tradfi');
  else if (test==='futu') open('futu','equity','tradfi');
  else if (test==='equity'||test==='ibkr'||test==='reference') open(test==='ibkr'?'ibkr':'schwab','equity','tradfi');
  else if (test==='readonly'||test==='contracts') open('okx');
  else if (test==='perpetual') open('binance','perpetual');
  else open('binance','spot');
  await tick();
  if (equityOrder) {
    ctx.ttSetMode('live'); await tick(); ctx.ttSetOrderType('LIMIT'); fill();
    await ctx.ttSubmitOrder();
    if (['blocked','disabled','halted'].includes(test)) {
      await confirm(); assert.equal(writes().length,0); return;
    }
    assert(s.pendingLivePayload);
    if (test==='price_notice') return assert(el('ttLiveConfirmDesc').textContent.includes('123'));
    if (test==='revoked') {s.liveSafety.can_trade_live=false; await confirm(); return assert.equal(writes().length,0);}
    if (['changed','reprice','lost_gate'].includes(test)) {
      ctx.navigator.locks={request:(k,fn)=>new Promise(r=>{release=()=>r(fn())})};
      const done=confirm();
      while(!release) await tick();
      if (test==='lost_gate') s.liveSafety.can_trade_live=false;
      else el(test==='changed'?'ttAmountInput':'ttPriceInput').value='2';
      release(); await done; return assert.equal(writes().length,0);
    }
    if (test==='wrong_feed') override=d=>{d.book.feed_source='other_live';d.book.mid_price=999};
    if (test==='wrong_venue') override=d=>{d.result.venue='ibkr'};
    if (test==='wrong_id') override=d=>{d.result.order_id=true};
    if (['wrong_fill','wrong_side','verified_fill'].includes(test)) override=d=>{
      d.result={order_id:'synthetic',status:'FILLED',symbol:test==='wrong_fill'?'WRONG':s.symbol,
                side:test==='wrong_side'?'SELL':s.side};
    };
    await confirm();
    assert.equal(writes().length,1);
    assert.equal(s.book.mid_price,123);
    const ok=['live_stock','verified_fill'].includes(test);
    assert.equal(el('ttOrderFeedback').className.includes('is-ok'),ok);
    assert.equal([...store.keys()].filter(k=>k.startsWith('pq-order-')).length,ok?0:1);
    return;
  }
  if (test==='stale_snapshot') {
    waitFor=''; open('bybit'); await tick(); release(); await tick();
    assert.equal(s.book.venue,'bybit'); assert.equal(s.account,null); return;
  }
  if (test==='futu') {check(requests[0],'moomoo','equity');assert.equal(s.book.venue,'moomoo');assert(!s.account);return;}
  if (test==='label_only'||test==='reference') {
    if(test==='label_only') ctx._activeVenueId='bybit';
    await actions(); assert.equal(writes().length,0); return;
  }
  if (test==='live') {
    ctx.ttSetMode('live'); await tick(); fill(); await ctx.ttSubmitOrder(); await confirm();
    assert.equal(writes().length,1); check(writes()[0],'binance','spot'); return;
  }
  if (test==='snapshot') return check(requests[0],'binance','spot');
  if (test==='poll') { await poll(); return check(requests.at(-1),'binance','spot'); }
  if (test==='paper'||test==='equity') {
    assert(s.account); await actions();
    assert.equal(writes().length,4);
    for (const r of writes()) check(r,test==='paper'?'binance':'schwab',test==='paper'?'spot':'equity');
    return;
  }
  if (['readonly','perpetual','ibkr','contracts'].includes(test)) {
    if(test==='ibkr') assert(!el('ttOrderBookBody').innerHTML.includes('50%'));
    if(test==='contracts') assert(!el('ttOrderBookBody').innerHTML.includes('>0.00</span>'));
    await actions();
    assert.equal(writes().length,0); assert.equal(s.account,null); assert.equal(sockets.length,0);
    assert.equal(el('ttOrderEstValue').textContent,'—'); assert(el('ttSubmitOrderBtn').disabled);
    check(requests[0],test==='ibkr'?'ibkr':test==='perpetual'?'binance':'okx',test==='ibkr'?'equity':'perpetual');
    return;
  }
  if (test==='mismatch'||test==='unavailable'||test==='bad_feed') {
    assert.equal(s.account,null); assert.equal(s.candles.length,0); assert(!el('ttOrderBookBody').innerHTML.includes('123'));
    fill(); await ctx.ttSubmitOrder(); assert.equal(writes().length,0);
    return;
  }
  assert(s.account && s.book && s.candles.length);
  if (test==='switch') {
    el('ttPriceHud').textContent='123'; el('ttPriceInput').value='123';
    open('bybit');
    assert.equal(s.account,null); assert.equal(s.book,null); assert.equal(s.candles.length,0);
    assert.equal(el('ttPriceInput').value,''); assert(!el('ttPriceHud').textContent.includes('123'));
    assert(!el('ttOrderBookBody').innerHTML.includes('123')); assert(sockets[0].closed);
    await tick(); assert.equal(sockets.length,1); check(requests.at(-1),'bybit','perpetual');
    return;
  }
  if (test==='confirm'||test==='late_lock') {
    ctx.ttSetMode('live'); await tick(); fill(); await ctx.ttSubmitOrder();
    assert(s.pendingLivePayload);
    if (test==='confirm') {open('bybit'); await confirm(); assert.equal(writes().length,0); return;}
    ctx.navigator.locks={request:(k,fn)=>new Promise(r=>{release=()=>r(fn())})};
    const done=confirm();
    while(!release) await tick();
    open('bybit'); release(); await done; assert.equal(writes().length,0); return;
  }
  waitFor=test==='late_order'?'order':test==='stale_reset'?'reset-paper':'book-trades';
  override=d=>{d.book.mid_price=999};
  fill();
  const done=test==='late_order'?ctx.ttSubmitOrder():test==='stale_reset'?ctx.ttResetPaperAccount():poll();
  assert(release); override=null; open('bybit'); await tick();
  release(); await done;
  assert.equal(s.account,null); assert.equal(s.book.venue,'bybit'); assert.equal(s.book.mid_price,123);
})().catch(err=>{console.error(err.message);process.exitCode=1});
"""
    result = subprocess.run(["node", "-", case], input=probe, text=True, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr[:300]


@pytest.mark.parametrize("route", [
    "/api/execution-mode", "/api/settings?source=ui", "/api/autopilot/control",
    "/api/resume", "/api/terminal/order", "/api/prediction/paper-bet",
    "/api/terminal/order-preview", "/api/kill",
])
def test_web_expired_session_does_not_replay_confirmed_changes(route):
    probe = r"""
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
const route=process.argv[2], code=fs.readFileSync('quant_system/dashboard/app_core.js','utf8');
const post=code.match(/async function postJsonApi\([\s\S]*?\n\}/)[0];
let calls=0, refreshes=0;
const ctx={CSRF:'', readJsonSafe:async res=>res.data,
  refreshCsrfToken:async()=>{ refreshes++; return true; },
  fetch:async url=>{ assert.equal(url,route); calls++;
    return calls===1?{status:403,data:{code:'CSRF_INVALID'}}:{status:200,data:{ok:true}}; }
};
vm.runInNewContext(post,ctx);
(async()=>{
  const {res}=await ctx.postJsonApi(route,{expected:{execution_mode:'paper'}});
  const retry=['/api/terminal/order-preview','/api/kill'].includes(route);
  assert.equal(calls,retry?2:1);
  assert.equal(refreshes,1);
  assert.equal(res.status,retry?200:403);
})().catch(e=>{console.error(e.message);process.exitCode=1});
"""
    result = subprocess.run(["node", "-", route], input=probe, text=True, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr[:240]
