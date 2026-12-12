/* PrismQuant — Optional Local Admin Auth, First-Run Onboarding Wizard, CTA Strategy Guide & Quant Academy */
(function () {
  'use strict';

  const _OB = {
    step: 1,
    totalSteps: 5,
    launchMode: 'zero_api', // 'zero_api' | 'broker_live'
    enableAuth: false,
    ctaProfile: 'balanced', // 'conservative' | 'balanced' | 'aggressive'
    authStatus: null,
  };

  const CTA_PRESETS = {
    conservative: {
      strategy_mode: 'pure_math_cta',
      cta_profile: 'conservative',
      cta_lookback_days: 40,
      cta_target_vol_pct: 10.0,
      cta_rebalance_bars: 12,
      cta_turnover_buffer: 0.4,
      cta_corr_cluster_damping: 0.85,
      max_positions: 6,
      max_position_pct: 0.22,
      intraday_stop_loss_pct: 0.06,
      daily_loss_limit_pct: 0.05,
      universe: 'SPY, QQQ, GLD, TLT, SHY, XLV',
    },
    balanced: {
      strategy_mode: 'pure_math_cta',
      cta_profile: 'balanced',
      cta_lookback_days: 20,
      cta_target_vol_pct: 15.0,
      cta_rebalance_bars: 8,
      cta_turnover_buffer: 0.3,
      cta_corr_cluster_damping: 0.65,
      max_positions: 5,
      max_position_pct: 0.30,
      intraday_stop_loss_pct: 0.085,
      daily_loss_limit_pct: 0.08,
      universe: 'SPY, QQQ, NVDA, AAPL, MSFT, GLD, TLT',
    },
    aggressive: {
      strategy_mode: 'pure_math_cta',
      cta_profile: 'aggressive',
      cta_lookback_days: 12,
      cta_target_vol_pct: 24.0,
      cta_rebalance_bars: 4,
      cta_turnover_buffer: 0.2,
      cta_corr_cluster_damping: 0.45,
      max_positions: 3,
      max_position_pct: 0.45,
      intraday_stop_loss_pct: 0.10,
      daily_loss_limit_pct: 0.10,
      universe: 'NVDA, AVGO, AMD, META, TSLA, QQQ, SMH',
    },
  };

  function _L(cn, en) {
    if (typeof loc === 'function') return loc(cn, en);
    return cn;
  }

  function _setFb(id, ok, msg) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = msg || '';
    el.className = 'cfg-feedback' + (msg ? (ok ? ' ok' : ' err') : '');
  }

  /* ==================== 0. 60fps 交互式 3D 光学三棱镜 + 色散光束 + 量子星轨引擎 ==================== */
  const _PRISM_ENGINES = {};

  function _mountPrism3D(canvasId, stageId) {
    const cv = document.getElementById(canvasId);
    const stage = document.getElementById(stageId);
    if (!cv || !stage) return;
    let eng = _PRISM_ENGINES[canvasId];
    if (eng && eng.running) return;

    if (!eng) {
      // 3D 三棱柱 6 顶点（上底 3 + 下底 3）
      const R = 1.08;
      const H = 1.25;
      const basePts = [0, 1, 2].map((i) => {
        const a = (i * 2 * Math.PI) / 3 - Math.PI / 2;
        return [Math.cos(a) * R, Math.sin(a) * R];
      });
      const verts = [
        ...basePts.map(([x, z]) => [x, -H, z]),
        ...basePts.map(([x, z]) => [x, H, z]),
      ];
      const faces = [
        { idx: [0, 1, 2], tint: 'rgba(125, 211, 252, 0.17)' },
        { idx: [3, 5, 4], tint: 'rgba(99, 102, 241, 0.16)' },
        { idx: [0, 1, 4, 3], tint: 'rgba(56, 189, 248, 0.13)' },
        { idx: [1, 2, 5, 4], tint: 'rgba(139, 92, 246, 0.13)' },
        { idx: [2, 0, 3, 5], tint: 'rgba(45, 212, 191, 0.13)' },
      ];
      const edges = [[0, 1], [1, 2], [2, 0], [3, 4], [4, 5], [5, 3], [0, 3], [1, 4], [2, 5]];
      const particles = [];
      for (let i = 0; i < 48; i += 1) {
        const phi = Math.acos(1 - (2 * (i + 0.5)) / 48);
        const theta = Math.PI * (1 + Math.sqrt(5)) * i;
        const rad = 1.7 + (i % 5) * 0.34;
        particles.push({
          x: rad * Math.sin(phi) * Math.cos(theta),
          y: rad * Math.cos(phi) * 0.78,
          z: rad * Math.sin(phi) * Math.sin(theta),
          r: 1.1 + (i % 3) * 0.65,
          hue: i % 3 === 0 ? '#38bdf8' : (i % 3 === 1 ? '#818cf8' : '#34d399'),
        });
      }
      eng = {
        running: false,
        raf: 0,
        t: 0,
        mx: 0,
        my: 0,
        tx: 0,
        ty: 0,
        verts,
        faces,
        edges,
        particles,
      };
      stage.addEventListener('mousemove', (ev) => {
        const rect = stage.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        eng.tx = ((ev.clientX - rect.left) / rect.width - 0.5) * 2;
        eng.ty = ((ev.clientY - rect.top) / rect.height - 0.5) * 2;
      });
      stage.addEventListener('mouseleave', () => {
        eng.tx = 0;
        eng.ty = 0;
      });
      _PRISM_ENGINES[canvasId] = eng;
    }

    function rot3D(x, y, z, ax, ay, az) {
      // Rotate Y
      const cy = Math.cos(ay), sy = Math.sin(ay);
      const x1 = x * cy + z * sy;
      const z1 = -x * sy + z * cy;
      // Rotate X
      const cx = Math.cos(ax), sx = Math.sin(ax);
      const y2 = y * cx - z1 * sx;
      const z2 = y * sx + z1 * cx;
      // Rotate Z
      const cz = Math.cos(az), sz = Math.sin(az);
      return [x1 * cz - y2 * sz, x1 * sz + y2 * cz, z2];
    }

    function proj(p, cx, cy, scale) {
      const fov = 5.4;
      const k = fov / (fov + p[2] + 2.4);
      return [cx + p[0] * scale * k, cy + p[1] * scale * k, p[2], k];
    }

    eng.running = true;
    const frame = () => {
      if (!eng.running) return;
      const rect = cv.getBoundingClientRect();
      if (!rect || rect.width < 40 || rect.height < 40) {
        eng.raf = requestAnimationFrame(frame);
        return;
      }
      const dpr = Math.min(2, (typeof window !== 'undefined' && window.devicePixelRatio) || 1);
      const w = Math.floor(rect.width);
      const h = Math.floor(rect.height);
      if (cv.width !== Math.floor(w * dpr) || cv.height !== Math.floor(h * dpr)) {
        cv.width = Math.floor(w * dpr);
        cv.height = Math.floor(h * dpr);
      }
      const ctx = cv.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      eng.t += 0.0085;
      eng.mx += (eng.tx - eng.mx) * 0.06;
      eng.my += (eng.ty - eng.my) * 0.06;

      // 3D 三棱镜重心放置在右侧黄金焦区，与左侧主标题形成完美构图平衡
      const cx = w * 0.72 + eng.mx * 16;
      const cy = h * 0.36 + eng.my * 12;
      const scale = Math.min(w, h) * 0.23;
      const ax = 0.42 + Math.sin(eng.t * 0.7) * 0.16 - eng.my * 0.35;
      const ay = eng.t * 0.95 + eng.mx * 0.55;
      const az = 0.26 + Math.cos(eng.t * 0.55) * 0.12;

      // 1. 柔和三棱镜内核光学晕染
      const glow = ctx.createRadialGradient(cx, cy, 4, cx, cy, scale * 1.9);
      glow.addColorStop(0, 'rgba(56, 189, 248, 0.24)');
      glow.addColorStop(0.45, 'rgba(99, 102, 241, 0.10)');
      glow.addColorStop(1, 'rgba(6, 11, 22, 0)');
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(cx, cy, scale * 1.9, 0, Math.PI * 2);
      ctx.fill();

      // 2. 光学色散：左侧柔和白光入射 -> 穿过 3D 三棱镜 -> 向右下色散出 5 束霓虹光谱
      ctx.save();
      const inGrad = ctx.createLinearGradient(cx - scale * 2.5, cy - scale * 0.55, cx - scale * 0.15, cy);
      inGrad.addColorStop(0, 'rgba(255, 255, 255, 0)');
      inGrad.addColorStop(0.7, 'rgba(226, 232, 240, 0.26)');
      inGrad.addColorStop(1, 'rgba(255, 255, 255, 0.52)');
      ctx.strokeStyle = inGrad;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.moveTo(cx - scale * 2.4, cy - scale * 0.52);
      ctx.lineTo(cx - scale * 0.12, cy);
      ctx.stroke();

      const spectrum = [
        { ang: -0.22, col: 'rgba(56, 189, 248, 0.42)', w: 2.2 },
        { ang: -0.06, col: 'rgba(96, 165, 250, 0.36)', w: 2.0 },
        { ang: 0.10, col: 'rgba(129, 140, 248, 0.34)', w: 1.9 },
        { ang: 0.26, col: 'rgba(167, 139, 250, 0.30)', w: 1.8 },
        { ang: 0.42, col: 'rgba(52, 211, 153, 0.28)', w: 1.7 },
      ];
      spectrum.forEach((ray, idx) => {
        const wobble = Math.sin(eng.t * 1.4 + idx * 0.7) * 0.04;
        const a = ray.ang + wobble;
        const ex = cx + Math.cos(a) * scale * 2.5;
        const ey = cy + Math.sin(a) * scale * 2.5;
        const rg = ctx.createLinearGradient(cx, cy, ex, ey);
        rg.addColorStop(0, ray.col);
        rg.addColorStop(1, 'rgba(56, 189, 248, 0)');
        ctx.strokeStyle = rg;
        ctx.lineWidth = ray.w;
        ctx.beginPath();
        ctx.moveTo(cx + scale * 0.08, cy);
        ctx.lineTo(ex, ey);
        ctx.stroke();
      });
      ctx.restore();

      // 3. 三条带 3D 倾斜角的精密星轨环
      const rings = [
        { rad: 1.75, tiltX: 1.12, tiltZ: 0.35, speed: 0.35, col: 'rgba(56, 189, 248, 0.22)', dash: [] },
        { rad: 2.18, tiltX: 1.28, tiltZ: -0.45, speed: -0.25, col: 'rgba(129, 140, 248, 0.18)', dash: [4, 6] },
        { rad: 1.42, tiltX: 0.88, tiltZ: 0.78, speed: 0.5, col: 'rgba(45, 212, 191, 0.16)', dash: [] },
      ];
      rings.forEach((rg) => {
        ctx.save();
        ctx.strokeStyle = rg.col;
        ctx.lineWidth = 1;
        if (rg.dash.length) ctx.setLineDash(rg.dash);
        ctx.beginPath();
        const segs = 64;
        for (let s = 0; s <= segs; s += 1) {
          const ang = (s / segs) * Math.PI * 2;
          const rx = Math.cos(ang) * rg.rad;
          const ry = Math.sin(ang) * rg.rad;
          const rp = rot3D(rx, ry, 0, rg.tiltX - eng.my * 0.25, eng.t * rg.speed + eng.mx * 0.3, rg.tiltZ);
          const pp = proj(rp, cx, cy, scale);
          if (s === 0) ctx.moveTo(pp[0], pp[1]);
          else ctx.lineTo(pp[0], pp[1]);
        }
        ctx.stroke();
        ctx.restore();
      });

      // 4. 3D 景深浮动量子微粒
      eng.particles.forEach((pt, idx) => {
        const rp = rot3D(pt.x, pt.y, pt.z, 0.25 - eng.my * 0.2, eng.t * 0.38 + eng.mx * 0.35, 0.12);
        const pp = proj(rp, cx, cy, scale);
        const alpha = Math.max(0.12, Math.min(0.75, (1.4 - pp[2] * 0.35) * 0.55));
        ctx.globalAlpha = alpha;
        ctx.fillStyle = pt.hue;
        ctx.beginPath();
        ctx.arc(pp[0], pp[1], Math.max(0.7, pt.r * pp[3]), 0, Math.PI * 2);
        ctx.fill();
        if (idx % 12 === 0) {
          ctx.globalAlpha = alpha * 0.28;
          ctx.beginPath();
          ctx.arc(pp[0], pp[1], pt.r * pp[3] * 3.2, 0, Math.PI * 2);
          ctx.fill();
        }
      });
      ctx.globalAlpha = 1;

      // 5. 3D 立体晶体三棱镜（按 Z 深度排序绘制半透明玻璃面 + 菲涅尔高光棱边）
      const tVerts = eng.verts.map((v) => proj(rot3D(v[0], v[1], v[2], ax, ay, az), cx, cy, scale));
      const sortedFaces = eng.faces
        .map((f) => {
          const avgZ = f.idx.reduce((acc, vi) => acc + tVerts[vi][2], 0) / f.idx.length;
          return { ...f, avgZ };
        })
        .sort((a, b) => b.avgZ - a.avgZ);

      sortedFaces.forEach((f) => {
        ctx.beginPath();
        f.idx.forEach((vi, k) => {
          const p = tVerts[vi];
          if (k === 0) ctx.moveTo(p[0], p[1]);
          else ctx.lineTo(p[0], p[1]);
        });
        ctx.closePath();
        ctx.fillStyle = f.tint;
        ctx.fill();
      });

      // 发光棱边 + 顶点高光
      ctx.lineWidth = 1.45;
      eng.edges.forEach(([a, b]) => {
        const pa = tVerts[a];
        const pb = tVerts[b];
        const depthFade = Math.max(0.28, Math.min(0.95, 0.72 - ((pa[2] + pb[2]) * 0.14)));
        ctx.strokeStyle = `rgba(186, 230, 253, ${depthFade.toFixed(2)})`;
        ctx.beginPath();
        ctx.moveTo(pa[0], pa[1]);
        ctx.lineTo(pb[0], pb[1]);
        ctx.stroke();
      });
      tVerts.forEach((p) => {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.85)';
        ctx.beginPath();
        ctx.arc(p[0], p[1], 2.2 * p[3], 0, Math.PI * 2);
        ctx.fill();
      });

      eng.raf = requestAnimationFrame(frame);
    };
    eng.raf = requestAnimationFrame(frame);
  }

  function _stopPrism3D(canvasId) {
    const eng = _PRISM_ENGINES[canvasId];
    if (!eng) return;
    eng.running = false;
    if (eng.raf) {
      cancelAnimationFrame(eng.raf);
      eng.raf = 0;
    }
  }

  /* ==================== 0.5 按时段随机动态问候语 & 解锁页随机量化格言库 ==================== */
  const _AUTH_HERO_QUOTES = [
    {
      badge: ['LLM大模型驱动的机构级量化基础设施', 'LLM-Driven Institutional Quant Infrastructure'],
      title: ['把不确定的市场波动，\n锻造成可验证的交易纪律。', 'Forge Market Uncertainty\nInto Verifiable Discipline.'],
      desc: ['一个本机工作台，统一 DuckDB 富数据仓、防泄漏因子研究、两阶段高保真回测、六层纵深风控与受控实盘。', 'One local workstation unifying DuckDB warehousing, leak-proof factor research, two-stage hi-fi backtesting, six-layer risk defense, and controlled execution.'],
    },
    {
      badge: ['科学证伪优先 · 拒绝过度拟合幻觉', 'Falsification First · Zero Overfit Illusion'],
      title: ['先证伪，再相信：\n让数据而非情绪掌管仓位。', 'Falsify Before You Trust:\nLet Evidence Govern Every Position.'],
      desc: ['所有新假设先过静态 PIT 门禁与 1.5× 摩擦成本粗筛，再接受 DSR 多重检验与红队压力拷问，不把噪音当 Alpha。', 'Every hypothesis faces static PIT gates, 1.5x friction screening, DSR multiple-testing penalties, and red-team stress tests before touching capital.'],
    },
    {
      badge: ['跨市场概率定价 · 数学边界优先', 'Cross-Market Probability · Math Over Guesswork'],
      title: ['不预测明天涨跌，\n只收割被验证的概率偏差。', 'Never Guess Tomorrow:\nHarvest Verified Probability Edge.'],
      desc: ['无论美股截面、永续资金费率还是事件合约盘口，只用统计显著性与实盘对账说话，远离拍脑袋押方向。', 'Across US equities, perpetual funding curves, and event orderbooks, rely on statistical significance and live reconciliation—never hunches.'],
    },
    {
      badge: ['成本第一性原理 · 滑点与费率真实扣减', 'Friction First Principles · Real Fee & Funding Accounting'],
      title: ['敬畏滑点、费率与回撤，\n活下来才有复利的资格。', 'Respect Fees, Slippage & Drawdown:\nSurvival Earns Compounding.'],
      desc: ['真实按 1h/4h/8h 周期核算永续资金费、VIP0 手续费与盘口深度冲击，每条回测曲线都经得起逐笔模拟盘对账。', 'Honest 1h/4h/8h funding settlement, VIP0 maker/taker fees, and L2 orderbook impact ensure every backtest survives paper reconciliation.'],
    },
    {
      badge: ['样本外物理气隙 · 严防未来函数', 'Holdout Air-Gap · Zero Look-Ahead Leakage'],
      title: ['宁可错过十次噪音行情，\n绝不把真金白银交给过拟合。', 'Better Miss Ten Noisy Swings\nThan Fund One Overfit Curve.'],
      desc: ['2025+ 留出集物理隔离、PIT 含下架合约时点宇宙与不可篡改试验总账，从工程底层封死幸存者偏差与偷看未来。', 'Air-gapped holdouts, point-in-time delisted contract archives, and append-only trial ledgers shut the door on survivorship and peeking bias.'],
    },
    {
      badge: ['事件驱动漏斗调度 · 算力反向倾斜', 'Event-Driven Falsification · Asymmetric Compute'],
      title: ['把算力留给最残酷的压测，\n把确定性留给冷静的数学边界。', 'Spend Compute on Red-Team Torture,\nNot Blind Parameter Tuning.'],
      desc: ['90% 弱假设在零 Token 阶段秒杀早停，将深度审查算力集中于跨市场盲测与极端波动冲击，拒绝盲目调参炼丹。', 'Kill 90% of weak ideas at zero LLM cost and focus frontier analysis on cross-market blind tests and tail-risk stress scenarios.'],
    },
    {
      badge: ['本地主权安全金库 · 零云端托管', 'Local Sovereign Vault · Zero Cloud Custody'],
      title: ['密钥不出本机，决策不靠盲猜：\n属于个人的机构级量化底座。', 'Keys Stay Local, Decisions Stay Rigorous:\nInstitutional Quant for Individuals.'],
      desc: ['本地 AES-GCM 硬件级金库封装、MFA 动态口令解锁与紧急一键 KILL 熔断，所有数据与策略资产完全掌握在你手中。', 'Encrypted local vault, TOTP MFA unlocking, and instant KILL-switch protection keep every key, dataset, and strategy under your sole control.'],
    },
    {
      badge: ['逐仓硬杠杆封顶 · 七道合约保命锁', 'Isolated Hard Caps · Seven-Layer Risk Guard'],
      title: ['市场永远在换挡，\n唯有纪律与止损线恒定不变。', 'Regimes Shift Without Warning;\nDiscipline and Stops Stay Constant.'],
      desc: ['HMM 体制识别动态降杠、标记价服务端止损与强平缓冲硬约束，极端插针来临时先保住本金再谈进攻。', 'Causal HMM regime scaling, mark-price server stops, and strict liquidation buffers protect principal first when extreme wicks strike.'],
    },
    {
      badge: ['可审计可复现 · 拒绝黑箱魔术', 'Auditable & Reproducible · No Black-Box Magic'],
      title: ['没有未来函数，没有幸存者幻觉：\n每条曲线都经得起逐笔对账。', 'No Look-Ahead, No Survivorship:\nEvery Curve Stands Trade-by-Trade Audit.'],
      desc: ['模拟盘与同期回测自动偏差核验，手续费、滑点与信号偏移超阈即刻触发 P0 警报，绝不拿纸面幻觉骗自己。', 'Automated paper-vs-backtest drift auditing triggers immediate P0 alerts when fees, slippage, or signals diverge beyond tolerance.'],
    },
    {
      badge: ['长期主义量化工程 · 证据驱动进化', 'Long-Horizon Quant Engineering · Evidence-Driven'],
      title: ['用工程消灭侥幸，\n用时间沉淀经得起证伪的 Alpha。', 'Eliminate Luck With Engineering;\nLet Time Compound Verified Alpha.'],
      desc: ['策略冻结攒足真实样本，挑战者独立影子账本并行赛马，用配对显著性检验决定晋级与淘汰。', 'Freeze incumbents to gather clean samples, race challengers on isolated shadow ledgers, and promote only on paired statistical proof.'],
    },
  ];
  let _curAuthHeroQuoteIdx = -1;

  function _pickNextAuthQuoteIdx(excludeIdx) {
    const n = _AUTH_HERO_QUOTES.length;
    if (n <= 1) return 0;
    let last = typeof excludeIdx === 'number' ? excludeIdx : -1;
    if (last < 0) {
      try {
        const saved = Number(sessionStorage.getItem('pq-auth-quote-idx'));
        if (Number.isInteger(saved) && saved >= 0 && saved < n) last = saved;
      } catch (_) {}
    }
    let idx = Math.floor(Math.random() * n);
    if (idx === last) idx = (idx + 1 + Math.floor(Math.random() * (n - 1))) % n;
    try { sessionStorage.setItem('pq-auth-quote-idx', String(idx)); } catch (_) {}
    return idx;
  }

  function _applyAuthHeroQuote(idx, animated) {
    const q = _AUTH_HERO_QUOTES[idx] || _AUTH_HERO_QUOTES[0];
    _curAuthHeroQuoteIdx = idx;
    const copyEl = document.getElementById('pqAuthHeroCopy');
    const badgeEl = document.getElementById('pqAuthHeroBadgeText');
    const titleEl = document.getElementById('pqAuthHeroTagline');
    const descEl = document.getElementById('pqAuthHeroDesc');
    const nextLbl = document.getElementById('pqHeroNextQuoteLbl');
    if (nextLbl) nextLbl.textContent = _L('换一句', 'Another');

    const writeText = () => {
      if (badgeEl) badgeEl.textContent = _L(q.badge[0], q.badge[1]);
      if (titleEl) titleEl.textContent = _L(q.title[0], q.title[1]);
      if (descEl) descEl.textContent = _L(q.desc[0], q.desc[1]);
    };

    if (animated && copyEl) {
      copyEl.classList.remove('is-quote-in');
      copyEl.classList.add('is-quote-out');
      setTimeout(() => {
        writeText();
        copyEl.classList.remove('is-quote-out');
        void copyEl.offsetWidth;
        copyEl.classList.add('is-quote-in');
      }, 150);
    } else {
      writeText();
    }
  }

  window.pqCycleAuthHeroQuote = function pqCycleAuthHeroQuote(animated) {
    const btn = document.getElementById('btnPqHeroNextQuote');
    if (btn && animated) {
      btn.classList.remove('is-spinning');
      void btn.offsetWidth;
      btn.classList.add('is-spinning');
      setTimeout(() => btn.classList.remove('is-spinning'), 460);
    }
    const nextIdx = _pickNextAuthQuoteIdx(_curAuthHeroQuoteIdx);
    _applyAuthHeroQuote(nextIdx, Boolean(animated));
  };

  function _pickRandomAuthGreeting() {
    const hr = new Date().getHours();
    let pool = [];
    if (hr >= 5 && hr < 9) {
      pool = [
        ['早上好', 'Good morning'],
        ['早上好，欢迎回来', 'Good morning · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    } else if (hr >= 9 && hr < 11.5) {
      pool = [
        ['上午好', 'Good morning'],
        ['上午好，欢迎回来', 'Good morning · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    } else if (hr >= 11.5 && hr < 14) {
      pool = [
        ['中午好', 'Good afternoon'],
        ['中午好，欢迎回来', 'Midday check-in · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    } else if (hr >= 14 && hr < 17.5) {
      pool = [
        ['下午好', 'Good afternoon'],
        ['下午好，欢迎回来', 'Good afternoon · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    } else if (hr >= 17.5 && hr < 19.5) {
      pool = [
        ['傍晚好', 'Good evening'],
        ['傍晚好，欢迎回来', 'Good evening · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    } else {
      pool = [
        ['晚上好', 'Good evening'],
        ['晚上好，欢迎回来', 'Good evening · Welcome back'],
        ['欢迎回到 PrismQuant', 'Welcome back to PrismQuant'],
        ['欢迎回来', 'Welcome back'],
      ];
    }
    const picked = pool[Math.floor(Math.random() * pool.length)] || pool[0];
    return _L(picked[0], picked[1]);
  }

  /* ==================== 1. 本地管理员账户认证 & 锁屏 ==================== */

  function _syncAdminUi(st) {
    _OB.authStatus = st || null;
    const enabled = Boolean(st && st.enabled);
    const authed = !enabled || Boolean(st && st.authenticated);
    const overlay = document.getElementById('pqAuthLockOverlay');
    const lockBtn = document.getElementById('btnAdminLock');
    const pill = document.getElementById('adminAuthStatusPill');
    const userInp = document.getElementById('cfgAdminUsername');
    const dispInp = document.getElementById('cfgAdminDisplayName');
    const enChk = document.getElementById('cfgAdminAuthEnabled');
    const curPwdRow = document.getElementById('adminCurPwdRow');
    const lockUserEl = document.getElementById('pqAuthLockUserHint');

    if (overlay) {
      const shouldShow = enabled && !authed;
      const wasOpen = overlay.classList.contains('open');
      if (shouldShow) {
        overlay.classList.remove('is-leaving');
        overlay.classList.add('open');
      } else if (wasOpen) {
        overlay.classList.add('is-leaving');
        setTimeout(() => {
          overlay.classList.remove('open', 'is-leaving');
        }, 260);
      } else {
        overlay.classList.remove('open', 'is-leaving');
      }
      const tamperBanner = document.getElementById('pqAuthTamperBanner');
      if (tamperBanner) tamperBanner.style.display = (st && st.tamper_locked) ? 'flex' : 'none';
      if (shouldShow) {
        const uInput = document.getElementById('pqAuthLoginUser');
        const rUser = document.getElementById('pqRecUser');
        if (uInput && !uInput.value && st && st.username) uInput.value = st.username;
        if (rUser && !rUser.value && st && st.username) rUser.value = st.username;
        if (lockUserEl) {
          lockUserEl.textContent = _L(
            `当前受保护管理员：${st.display_name || st.username}`,
            `Protected Admin: ${st.display_name || st.username}`
          );
        }
        if (!wasOpen) {
          const greetEl = document.getElementById('pqAuthGreetingTitle');
          if (greetEl) greetEl.textContent = _pickRandomAuthGreeting();
          _applyAuthHeroQuote(_pickNextAuthQuoteIdx(-1), false);
        }
        if (st && st.tamper_locked) {
          window.pqSwitchAuthTab('recovery');
        }
        _mountPrism3D('pqAuthPrismCanvas', 'pqAuthHeroStage');
      } else {
        _stopPrism3D('pqAuthPrismCanvas');
      }
    }
    if (lockBtn) {
      lockBtn.style.display = (enabled && authed) ? 'inline-flex' : 'none';
      if (st && st.display_name) {
        lockBtn.title = _L(`已登录：${st.display_name}（点击一键锁屏）`, `Signed in: ${st.display_name} (Click to lock)`);
      }
    }
    if (pill) {
      pill.className = 'pill ' + (enabled ? 'pill-gain' : 'pill-mute');
      pill.textContent = enabled
        ? _L(`已启用 · ${st.display_name || st.username}`, `Enabled · ${st.display_name || st.username}`)
        : _L('免登模式（本机）', 'Local No-Login');
    }
    if (enChk) enChk.checked = enabled;
    if (userInp && st && st.username) userInp.value = st.username;
    if (dispInp && st && st.display_name) dispInp.value = st.display_name;
    if (curPwdRow) curPwdRow.style.display = enabled ? 'grid' : 'none';
    _syncPortalBadges();
  }

  window.pqRefreshAdminAuthStatus = async function pqRefreshAdminAuthStatus(checkOnboarding) {
    try {
      const r = await fetch('/api/auth/status', { cache: 'no-store' });
      const data = await r.json();
      if (!data || !data.ok) return null;
      _syncAdminUi(data);
      if (checkOnboarding && data.should_show_onboarding) {
        let dismissed = false;
        try { dismissed = sessionStorage.getItem('pq-ob-dismissed') === '1'; } catch (_) {}
        if (!dismissed) {
          setTimeout(() => window.openOnboardingWizard(1), 650);
        }
      }
      return data;
    } catch (_) {
      return null;
    }
  };

  const OB_HERO_COPY = {
    1: {
      eyebrow: ['STEP 1 OF 5 · 启动模式', 'STEP 1 OF 5 · LAUNCH MODE'],
      title: ['1 分钟搭好你的本机量化研究工作台。', 'Build your local quant desk in 60 seconds.'],
      desc: ['零密钥即可运行 0 API 沙盒体验全部因子研究、回测与模拟盘，也可无缝衔接真实券商与六层风控。', 'Start instantly with the Zero-API Sandbox, or connect live brokers with 6-layer risk protection.'],
    },
    2: {
      eyebrow: ['STEP 2 OF 5 · 本地零信任安全', 'STEP 2 OF 5 · LOCAL ZERO-TRUST'],
      title: ['密钥与账户完全留在本机，零云端托管。', 'Zero cloud custody. Everything stays on your machine.'],
      desc: ['采用 scrypt 随机盐哈希与 HttpOnly 会话 Cookie，本机单人可保持免登，远程或多人访问一键加锁。', 'Salted scrypt password hashing with HttpOnly sessions. Keep localhost frictionless or enable lock anytime.'],
    },
    3: {
      eyebrow: ['STEP 3 OF 5 · 渠道与 LLM大模型生态', 'STEP 3 OF 5 · VENUES & LLM HUB'],
      title: ['贯通 5 大交易渠道与 11 端本地 LLM大模型 Agent。', 'Unified across 5 venues and 11 local LLM Agents.'],
      desc: ['美股 23H 夜盘实时 L1 NBBO、加密 7×24 毫秒 WebSocket、以及标准 JSON-RPC 2.0 STDIO MCP 桥接（含 Z Code Agents）。', 'US 23H overnight L1 NBBO, 24/7 crypto WebSocket streams, and native STDIO MCP for 11 LLM clients incl. Z Code Agents.'],
    },
    4: {
      eyebrow: ['STEP 4 OF 5 · 首个 CTA 策略', 'STEP 4 OF 5 · FIRST CTA STRATEGY'],
      title: ['不靠盲目调参，靠波动率与纪律穿越牛熊。', 'Survive every regime with volatility targeting and discipline.'],
      desc: ['内置波动率目标倒数加权、跨品种相关性聚类降权与换手缓冲带，直接砍掉无效手续费磨损。', 'Volatility targeting, correlation cluster damping, and turnover buffers built directly into your CTA engine.'],
    },
    5: {
      eyebrow: ['STEP 5 OF 5 · 量化知识科普', 'STEP 5 OF 5 · QUANT HANDBOOK'],
      title: ['从零看懂截面、订单流、因子与防偷看盲测。', 'Master cross-section, orderflow, factors, and OOS discipline.'],
      desc: ['配套内置《新手量化知识科普手册》，一步步带你建立严谨的机构级量化研究思维。', 'Built-in Quant Beginner Handbook guiding you from raw candles to strict out-of-sample verification.'],
    },
  };

  function _syncPortalBadges() {
    const isDark = document.documentElement.getAttribute('data-theme') !== 'light';
    document.querySelectorAll('.pq-portal-theme-lbl').forEach((el) => {
      el.textContent = isDark ? _L('夜间深色', 'Dark') : _L('日间浅色', 'Light');
    });
    const curL = (typeof _curLang !== 'undefined' && _curLang) ? _curLang : 'zh-CN';
    const langNames = { 'zh-CN': '简体中文', 'zh-TW': '繁體中文', en: 'English', ja: '日本語', ko: '한국어', de: 'Deutsch', fr: 'Français', es: 'Español' };
    document.querySelectorAll('.pq-portal-lang-lbl').forEach((el) => {
      el.textContent = langNames[curL] || curL;
    });
  }

  window.pqPortalToggleTheme = function pqPortalToggleTheme() {
    const next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    if (typeof applyTheme === 'function') applyTheme(next, true);
    else document.documentElement.setAttribute('data-theme', next);
    _syncPortalBadges();
  };

  window.pqPortalCycleLang = function pqPortalCycleLang() {
    const order = ['zh-CN', 'en', 'zh-TW', 'ja', 'ko', 'de', 'fr', 'es'];
    const cur = (typeof _curLang !== 'undefined' && _curLang) ? _curLang : 'zh-CN';
    const next = order[(order.indexOf(cur) + 1) % order.length];
    if (typeof setLanguage === 'function') setLanguage(next, true);
    _syncPortalBadges();
    if (_curAuthHeroQuoteIdx >= 0) _applyAuthHeroQuote(_curAuthHeroQuoteIdx, false);
    const greetEl = document.getElementById('pqAuthGreetingTitle');
    if (greetEl && document.getElementById('pqAuthLockOverlay')?.classList.contains('open')) {
      greetEl.textContent = _pickRandomAuthGreeting();
    }
    _renderOnboardingStep();
  };

  window.pqSwitchAuthTab = function pqSwitchAuthTab(tab) {
    const clean = tab === 'recovery' ? 'recovery' : 'login';
    document.querySelectorAll('#pqAuthModeSeg button').forEach((b) => {
      b.classList.toggle('active', b.dataset.authtab === clean);
    });
    const pLogin = document.getElementById('pqAuthPaneLogin');
    const pRec = document.getElementById('pqAuthPaneRecovery');
    if (pLogin) pLogin.classList.toggle('active', clean === 'login');
    if (pRec) pRec.classList.toggle('active', clean === 'recovery');
  };

  window.pqToggleAuthDisclaimer = function pqToggleAuthDisclaimer() {
    const box = document.getElementById('pqAuthDisclaimerBox');
    if (!box) return;
    box.style.display = box.style.display === 'none' ? 'block' : 'none';
  };

  window.pqSubmitTotpReset = async function pqSubmitTotpReset() {
    const u = (document.getElementById('pqRecUser')?.value || '').trim();
    const code = (document.getElementById('pqRecTotpCode')?.value || '').trim();
    const newPwd = document.getElementById('pqRecNewPwd')?.value || '';
    const newPwd2 = document.getElementById('pqRecNewPwd2')?.value || '';
    const fb = document.getElementById('pqRecFeedback');
    const btn = document.getElementById('btnPqRecTotp');
    if (!u || !/^\d{6}$/.test(code) || newPwd.length < 6) {
      if (fb) fb.textContent = _L('请填写管理员账号、6 位动态验证码与至少 6 位新密码', 'Enter username, 6-digit Authenticator code, and new password (6+ chars)');
      return;
    }
    if (newPwd !== newPwd2) {
      if (fb) fb.textContent = _L('两次输入的新密码不一致，请重新核对', 'The two new passwords do not match');
      return;
    }
    if (btn) btn.disabled = true;
    if (fb) fb.textContent = '';
    try {
      const { res, data } = await postJsonApi('/api/auth/reset-totp', {
        username: u,
        totp_code: code,
        new_password: newPwd,
      });
      if (!res.ok || !data.ok) {
        if (fb) fb.textContent = data.error || _L('验证器校验失败', 'Authenticator verification failed');
        return;
      }
      ['pqRecTotpCode', 'pqRecNewPwd', 'pqRecNewPwd2'].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.value = '';
      });
      window.pqSwitchAuthTab('login');
      await window.pqRefreshAdminAuthStatus(false);
      if (typeof fetchDashboardData === 'function') fetchDashboardData();
      if (typeof showToast === 'function') {
        showToast('success', _L('密码已重置', 'Password Reset'), _L('身份验证器校验通过，已自动登录工作台。', 'Verified via Authenticator and signed in.'));
      }
    } catch (err) {
      if (fb) fb.textContent = _L('网络异常：', 'Network error: ') + String(err.message || err);
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.pqSubmitFactoryReset = async function pqSubmitFactoryReset() {
    const phrase = (document.getElementById('pqFactoryPhrase')?.value || '').trim();
    const fb = document.getElementById('pqFactoryFeedback');
    const btn = document.getElementById('btnPqFactoryReset');
    if (phrase.toUpperCase() !== 'RESET-PRISMQUANT') {
      if (fb) fb.textContent = _L('请准确输入 RESET-PRISMQUANT 以确认恢复出厂设置', 'Please type RESET-PRISMQUANT to confirm factory reset');
      return;
    }
    if (btn) btn.disabled = true;
    if (fb) fb.textContent = '';
    try {
      const { res, data } = await postJsonApi('/api/auth/factory-reset', { confirm_phrase: phrase });
      if (!res.ok || !data.ok) {
        if (fb) fb.textContent = data.error || _L('恢复出厂设置失败', 'Factory reset failed');
        return;
      }
      if (typeof showToast === 'function') {
        showToast('warn', _L('系统已恢复出厂设置', 'Factory Reset Complete'), _L('已清空所有券商密钥、金库与管理员配置。', 'All secrets, vault keys, and admin credentials wiped.'));
      }
      window.location.reload();
    } catch (err) {
      if (fb) fb.textContent = _L('网络异常：', 'Network error: ') + String(err.message || err);
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.pqSubmitAdminLogin = async function pqSubmitAdminLogin(ev) {
    if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
    const u = (document.getElementById('pqAuthLoginUser')?.value || '').trim();
    const p = document.getElementById('pqAuthLoginPwd')?.value || '';
    const ack = document.getElementById('pqAuthDisclaimerAck');
    const errEl = document.getElementById('pqAuthLoginError');
    const btn = document.getElementById('btnPqAuthLogin');
    if (ack && !ack.checked) {
      if (errEl) errEl.textContent = _L('请先勾选确认法律风险与免责声明', 'Please acknowledge the legal risk & disclaimer first');
      return;
    }
    if (!u || !p) {
      if (errEl) errEl.textContent = _L('请输入管理员账号与密码', 'Please enter admin username and password');
      return;
    }
    if (btn) btn.disabled = true;
    if (errEl) errEl.textContent = '';
    try {
      const { res, data } = await postJsonApi('/api/auth/login', { username: u, password: p });
      if (!res.ok || !data.ok) {
        if (errEl) errEl.textContent = data.error || _L('账号或密码错误', 'Invalid username or password');
        return;
      }
      const pwdEl = document.getElementById('pqAuthLoginPwd');
      if (pwdEl) pwdEl.value = '';
      await window.pqRefreshAdminAuthStatus(false);
      if (typeof fetchDashboardData === 'function') fetchDashboardData();
      if (typeof showToast === 'function') {
        showToast('success', _L('登录成功', 'Signed In'), _L(`欢迎回来，${data.display_name || data.username}`, `Welcome back, ${data.display_name || data.username}`));
      }
    } catch (err) {
      if (errEl) errEl.textContent = _L('网络异常：', 'Network error: ') + String(err.message || err);
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.pqAdminLockNow = async function pqAdminLockNow() {
    try {
      await postJsonApi('/api/auth/logout', {});
    } catch (_) {}
    if (typeof closeSettingsDrawer === 'function') closeSettingsDrawer();
    await window.pqRefreshAdminAuthStatus(false);
  };

  window.pqSaveAdminAccountSettings = async function pqSaveAdminAccountSettings() {
    const enabled = Boolean(document.getElementById('cfgAdminAuthEnabled')?.checked);
    const username = (document.getElementById('cfgAdminUsername')?.value || '').trim();
    const displayName = (document.getElementById('cfgAdminDisplayName')?.value || '').trim();
    const newPwd = document.getElementById('cfgAdminNewPwd')?.value || '';
    const newPwd2 = document.getElementById('cfgAdminNewPwd2')?.value || '';
    const curPwd = document.getElementById('cfgAdminCurPwd')?.value || '';

    if (newPwd && newPwd !== newPwd2) {
      _setFb('adminAuthFeedback', false, _L('两次输入的新密码不一致', 'New passwords do not match'));
      return;
    }
    if (enabled && !_OB.authStatus?.has_password && newPwd.length < 6) {
      _setFb('adminAuthFeedback', false, _L('首次启用登录保护须设置至少 6 位密码', 'Password must be at least 6 characters when enabling auth'));
      return;
    }

    _setFb('adminAuthFeedback', true, _L('正在保存管理员账户配置…', 'Saving admin account settings...'));
    try {
      const { res, data } = await postJsonApi('/api/auth/setup', {
        enabled,
        username,
        display_name: displayName || username,
        password: newPwd || undefined,
        current_password: curPwd || undefined,
      });
      if (!res.ok || !data.ok) {
        _setFb('adminAuthFeedback', false, data.error || ('HTTP ' + res.status));
        return;
      }
      ['cfgAdminNewPwd', 'cfgAdminNewPwd2', 'cfgAdminCurPwd'].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.value = '';
      });
      _setFb('adminAuthFeedback', true, data.message || _L('管理员账户配置已保存', 'Admin account saved'));
      await window.pqRefreshAdminAuthStatus(false);
    } catch (err) {
      _setFb('adminAuthFeedback', false, _L('保存失败：', 'Save failed: ') + String(err.message || err));
    }
  };

  /* ==================== 2. 首次启动交互式引导系统（5 步向导） ==================== */

  function _renderOnboardingStep() {
    const step = _OB.step;
    document.querySelectorAll('#pqOnboardingSteps .ob-step-pill').forEach((el) => {
      const s = Number(el.dataset.step || 0);
      el.classList.toggle('active', s === step);
      el.classList.toggle('done', s < step);
    });
    document.querySelectorAll('#pqOnboardingBody .ob-pane').forEach((pane) => {
      pane.classList.toggle('active', Number(pane.dataset.step || 0) === step);
    });
    const hero = OB_HERO_COPY[step] || OB_HERO_COPY[1];
    const hEy = document.getElementById('obHeroEyebrow');
    const hTi = document.getElementById('obHeroTitle');
    const hDe = document.getElementById('obHeroDesc');
    if (hEy) hEy.textContent = _L(hero.eyebrow[0], hero.eyebrow[1]);
    if (hTi) hTi.textContent = _L(hero.title[0], hero.title[1]);
    if (hDe) hDe.textContent = _L(hero.desc[0], hero.desc[1]);

    const prevBtn = document.getElementById('btnObPrev');
    const nextBtn = document.getElementById('btnObNext');
    const finishBtn = document.getElementById('btnObFinish');
    if (prevBtn) prevBtn.style.display = step > 1 ? 'inline-flex' : 'none';
    if (nextBtn) nextBtn.style.display = step < _OB.totalSteps ? 'inline-flex' : 'none';
    if (finishBtn) finishBtn.style.display = step === _OB.totalSteps ? 'inline-flex' : 'none';

    // Step 3 依据启动模式自动展示零 API 提示或券商 API 快捷入口
    const zBox = document.getElementById('obApiZeroHint');
    const bBox = document.getElementById('obApiBrokerBox');
    if (zBox) zBox.style.display = _OB.launchMode === 'zero_api' ? 'block' : 'none';
    if (bBox) bBox.style.display = _OB.launchMode === 'broker_live' ? 'block' : 'none';
    _syncPortalBadges();
  }

  window.obJumpStep = function obJumpStep(targetStep) {
    const s = Math.max(1, Math.min(_OB.totalSteps, Number(targetStep) || 1));
    _OB.step = s;
    _setFb('obStepFeedback', true, '');
    _renderOnboardingStep();
  };

  window.openOnboardingWizard = function openOnboardingWizard(startStep) {
    _OB.step = Math.max(1, Math.min(_OB.totalSteps, Number(startStep) || 1));
    const bd = document.getElementById('pqOnboardingBackdrop');
    if (bd) bd.classList.add('open');
    window.obSelectLaunchMode(_OB.launchMode);
    window.obSelectCtaProfile(_OB.ctaProfile);
    _renderOnboardingStep();
    _mountPrism3D('pqObPrismCanvas', 'pqObHeroStage');
  };

  window.closeOnboardingWizard = function closeOnboardingWizard(markSkipped) {
    const bd = document.getElementById('pqOnboardingBackdrop');
    if (bd) bd.classList.remove('open');
    _stopPrism3D('pqObPrismCanvas');
    if (markSkipped) {
      try { sessionStorage.setItem('pq-ob-dismissed', '1'); } catch (_) {}
      postJsonApi('/api/onboarding/complete', { completed: true, launch_mode: _OB.launchMode }).catch(() => {});
    }
  };

  window.obSelectLaunchMode = function obSelectLaunchMode(mode) {
    _OB.launchMode = mode === 'broker_live' ? 'broker_live' : 'zero_api';
    document.querySelectorAll('#obLaunchModeGrid .ob-choice-card').forEach((card) => {
      card.classList.toggle('active', card.dataset.mode === _OB.launchMode);
    });
    _renderOnboardingStep();
  };

  window.obToggleAuthMode = function obToggleAuthMode(enable) {
    _OB.enableAuth = Boolean(enable);
    document.querySelectorAll('#obAuthModeGrid .ob-choice-card').forEach((card) => {
      card.classList.toggle('active', (card.dataset.auth === 'enable') === _OB.enableAuth);
    });
    const form = document.getElementById('obAuthFormBox');
    if (form) form.style.display = _OB.enableAuth ? 'grid' : 'none';
  };

  window.obSelectCtaProfile = function obSelectCtaProfile(profile) {
    _OB.ctaProfile = CTA_PRESETS[profile] ? profile : 'balanced';
    const preset = CTA_PRESETS[_OB.ctaProfile];
    document.querySelectorAll('#obCtaProfileGrid .ob-choice-card').forEach((card) => {
      card.classList.toggle('active', card.dataset.profile === _OB.ctaProfile);
    });
    const uniEl = document.getElementById('obCtaUniverseInput');
    const lbEl = document.getElementById('obCtaLookbackInput');
    const volEl = document.getElementById('obCtaTargetVolInput');
    const slEl = document.getElementById('obCtaStopLossInput');
    if (uniEl) uniEl.value = preset.universe;
    if (lbEl) lbEl.value = String(preset.cta_lookback_days);
    if (volEl) volEl.value = String(preset.cta_target_vol_pct);
    if (slEl) slEl.value = String(Math.round(preset.intraday_stop_loss_pct * 1000) / 10);
  };

  window.obGoStep = async function obGoStep(delta) {
    const next = _OB.step + Number(delta || 0);
    // Step 2 若用户勾选开启管理员账户，在点「下一步」时立即校验并落盘
    if (_OB.step === 2 && delta > 0 && _OB.enableAuth) {
      const u = (document.getElementById('obAdminUser')?.value || '').trim();
      const d = (document.getElementById('obAdminDisplay')?.value || '').trim();
      const p1 = document.getElementById('obAdminPwd')?.value || '';
      const p2 = document.getElementById('obAdminPwd2')?.value || '';
      if (!u || p1.length < 6) {
        _setFb('obStepFeedback', false, _L('请填写管理员用户名与至少 6 位密码', 'Enter admin username and a password of at least 6 characters'));
        return;
      }
      if (p1 !== p2) {
        _setFb('obStepFeedback', false, _L('两次输入的管理员密码不一致', 'Admin passwords do not match'));
        return;
      }
      const { res, data } = await postJsonApi('/api/auth/setup', {
        enabled: true,
        username: u,
        display_name: d || u,
        password: p1,
      });
      if (!res.ok || !data.ok) {
        _setFb('obStepFeedback', false, data.error || _L('创建管理员失败', 'Failed to create admin account'));
        return;
      }
      _setFb('obStepFeedback', true, _L('管理员账户已创建并自动登录', 'Admin account created and signed in'));
      await window.pqRefreshAdminAuthStatus(false);
    } else {
      _setFb('obStepFeedback', true, '');
    }

    _OB.step = Math.max(1, Math.min(_OB.totalSteps, next));
    _renderOnboardingStep();
  };

  window.obFinishWizard = async function obFinishWizard(openAcademyAfter) {
    const preset = CTA_PRESETS[_OB.ctaProfile] || CTA_PRESETS.balanced;
    const rawUni = (document.getElementById('obCtaUniverseInput')?.value || '').trim();
    const syms = rawUni
      ? rawUni.split(/[,，\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean)
      : [];
    const lookback = Number(document.getElementById('obCtaLookbackInput')?.value || preset.cta_lookback_days);
    const targetVol = Number(document.getElementById('obCtaTargetVolInput')?.value || preset.cta_target_vol_pct);
    const stopLossPct = Number(document.getElementById('obCtaStopLossInput')?.value || (preset.intraday_stop_loss_pct * 100)) / 100;

    try {
      await postJsonApi('/api/settings', {
        config: {
          strategy_mode: preset.strategy_mode,
          custom_universe: syms,
          strategy_overrides: {
            cta_profile: _OB.ctaProfile,
            cta_lookback_days: lookback,
            cta_target_vol_pct: targetVol,
            cta_rebalance_bars: preset.cta_rebalance_bars,
            cta_turnover_buffer: preset.cta_turnover_buffer,
            cta_corr_cluster_damping: preset.cta_corr_cluster_damping,
          },
          risk_overrides: {
            max_positions: preset.max_positions,
            max_position_pct: preset.max_position_pct,
            intraday_stop_loss_pct: stopLossPct,
            daily_loss_limit_pct: preset.daily_loss_limit_pct,
          },
        },
      });
      await postJsonApi('/api/onboarding/complete', {
        completed: true,
        launch_mode: _OB.launchMode,
      });
    } catch (_) {}

    window.closeOnboardingWizard(false);
    if (typeof showToast === 'function') {
      showToast(
        'success',
        _L('初始配置已完成', 'Setup Complete'),
        _OB.launchMode === 'zero_api'
          ? _L('已进入零 API 极速体验模式，首个 CTA 策略与模拟盘已就绪。', 'Zero-API Sandbox ready with your first CTA strategy.')
          : _L('策略配置已就绪，随时可在「设置 → 交易渠道」补充券商 API。', 'CTA strategy saved; configure broker API keys anytime in Settings.')
      );
    }
    if (openAcademyAfter) {
      window.openQuantAcademy();
    } else if (_OB.launchMode === 'broker_live' && typeof openSettingsDrawer === 'function') {
      openSettingsDrawer('venue');
    } else if (typeof fetchDashboardData === 'function') {
      fetchDashboardData();
    }
  };

  window.openQuantAcademy = function openQuantAcademy() {
    if (typeof openSettingsDrawer === 'function') {
      openSettingsDrawer('manuals').then(() => {
        if (typeof switchManualsSubTab === 'function') {
          switchManualsSubTab('quant_guide');
        }
      });
    }
  };

  /* ==================== 3. 设置 → 策略库：CTA 策略参数与引导模板 ==================== */

  window.populateCtaStrategyGuide = function populateCtaStrategyGuide(cfg, strategyCatalog) {
    if (!cfg) return;
    const so = cfg.strategy_overrides || {};
    const prof = String(so.cta_profile || 'balanced');
    document.querySelectorAll('#ctaGuidePresets .cta-preset-card').forEach((card) => {
      card.classList.toggle('active', card.dataset.ctaPreset === prof);
    });
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && val != null) el.value = String(val);
    };
    setVal('cfgCtaLookbackDays', so.cta_lookback_days ?? 20);
    setVal('cfgCtaTargetVolPct', so.cta_target_vol_pct ?? 15.0);
    setVal('cfgCtaRebalanceBars', so.cta_rebalance_bars ?? 8);
    setVal('cfgCtaTurnoverBuffer', so.cta_turnover_buffer ?? 0.30);
    setVal('cfgCtaCorrDamping', so.cta_corr_cluster_damping ?? 0.65);
    if (typeof pqSelectInit === 'function' && document.getElementById('pqCtaMainStrat')) {
      const opts = [
        { value: 'pure_math_cta', label: _L('纯数学 CTA 动量风控 (推荐)', 'Pure Math CTA Momentum (Rec)') },
        { value: 'core_index', label: _L('核心指数多周期趋势', 'Core Index Trend') },
        { value: 'broad_quant_50', label: _L('宽基 50 标的截面轮动', 'Broad 50 Cross-Sectional') },
      ];
      const cat = Array.isArray(strategyCatalog) ? strategyCatalog : [];
      cat.forEach((s) => {
        if (s && s.is_custom && !opts.some((o) => o.value === s.name)) {
          opts.push({ value: s.name, label: `[Custom] ${s.label_cn || s.name}` });
        }
      });
      pqSelectInit('pqCtaMainStrat', opts, cfg.strategy_mode || 'pure_math_cta', () => {});
    }
  };

  window.applyCtaGuidePreset = function applyCtaGuidePreset(profile) {
    const preset = CTA_PRESETS[profile];
    if (!preset) return;
    document.querySelectorAll('#ctaGuidePresets .cta-preset-card').forEach((card) => {
      card.classList.toggle('active', card.dataset.ctaPreset === profile);
    });
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.value = String(val);
    };
    setVal('cfgCtaLookbackDays', preset.cta_lookback_days);
    setVal('cfgCtaTargetVolPct', preset.cta_target_vol_pct);
    setVal('cfgCtaRebalanceBars', preset.cta_rebalance_bars);
    setVal('cfgCtaTurnoverBuffer', preset.cta_turnover_buffer);
    setVal('cfgCtaCorrDamping', preset.cta_corr_cluster_damping);
    setVal('cfgQuickMaxPositions', preset.max_positions);
    setVal('cfgQuickMaxPosPct', Math.round(preset.max_position_pct * 100));
    if (typeof pqSelectSetValue === 'function') {
      pqSelectSetValue('pqCtaMainStrat', preset.strategy_mode, false);
    }
    _setFb(
      'ctaGuideFeedback',
      true,
      _L('已填入推荐配方参数，点击下方「保存 CTA 策略参数」即刻生效。', 'Recommended preset applied. Click "Save CTA Parameters" to persist.')
    );
  };

  window.saveCtaStrategyGuide = async function saveCtaStrategyGuide() {
    const activeCard = document.querySelector('#ctaGuidePresets .cta-preset-card.active');
    const profile = (activeCard && activeCard.dataset.ctaPreset) ? activeCard.dataset.ctaPreset : 'custom';
    const stratMode = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqCtaMainStrat') : '') || 'pure_math_cta';
    const payload = {
      config: {
        strategy_mode: stratMode,
        strategy_overrides: {
          cta_profile: profile,
          cta_lookback_days: Number(document.getElementById('cfgCtaLookbackDays')?.value || 20),
          cta_target_vol_pct: Number(document.getElementById('cfgCtaTargetVolPct')?.value || 15),
          cta_rebalance_bars: Number(document.getElementById('cfgCtaRebalanceBars')?.value || 8),
          cta_turnover_buffer: Number(document.getElementById('cfgCtaTurnoverBuffer')?.value || 0.3),
          cta_corr_cluster_damping: Number(document.getElementById('cfgCtaCorrDamping')?.value || 0.65),
        },
      },
    };
    _setFb('ctaGuideFeedback', true, _L('正在保存 CTA 策略参数…', 'Saving CTA strategy parameters...'));
    try {
      const { res, data } = await postJsonApi('/api/settings', payload);
      if (!res.ok || !data.ok) {
        _setFb('ctaGuideFeedback', false, data.error || ('HTTP ' + res.status));
        return;
      }
      _setFb('ctaGuideFeedback', true, _L('CTA 策略与风控参数已保存并实时同步。', 'CTA strategy parameters saved and synced.'));
      if (typeof fetchDashboardData === 'function') fetchDashboardData();
    } catch (err) {
      _setFb('ctaGuideFeedback', false, _L('保存失败：', 'Save failed: ') + String(err.message || err));
    }
  };

  /* ==================== 初始化钩子 ==================== */
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      window.pqRefreshAdminAuthStatus(true);
    });
  } else {
    window.pqRefreshAdminAuthStatus(true);
  }
})();
