/* P2-03 actual browser acceptance, local HTTP and real Chromium. */
const { chromium }=require('playwright');
const { spawn }=require('node:child_process');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const ROOT=path.resolve(__dirname,'..'), DOCS=path.join(ROOT,'docs');
const site=process.env.RADAR_ACCEPTANCE_URL;
const read=async (page,p)=>site
  ? (await page.request.get(new URL(p,site).href)).json()
  : JSON.parse(fs.readFileSync(path.join(DOCS,p),'utf8'));
const pct=x=>(x*100).toFixed(1)+'%';
const delay=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  const server=site?null:spawn('python3',['-m','http.server','8765','--bind','127.0.0.1','--directory',DOCS],{stdio:'ignore'});
  let browser;
  try{
    if(server)await delay(900);
    browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||undefined});
    const page=await browser.newPage({viewport:{width:1366,height:900}});
    const errors=[],failed=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('requestfailed',r=>failed.push(r.url()+':'+r.failure()?.errorText));
    const response=await page.goto(site||'http://127.0.0.1:8765/',{waitUntil:'networkidle',timeout:30000});
    assert.equal(response.status(),200);
    await page.waitForFunction(()=>document.getElementById('p203-research')?.dataset.status==='loaded',{timeout:30000});
    assert.deepEqual(errors,[],'JS exceptions');
    assert.deepEqual(failed,[],'failed HTTP requests');
    const readiness=await read(page,'model_readiness.json');
    const text=await page.locator('#p203-research').innerText();
    const ext=await read(page,'p2_02_extended_validation.json');
    const mu=await read(page,'p2_02_failure_and_multiplicity.json');
    const up=await read(page,'p2_03_uptrend_early_warning_research.json');
    for(const h of ['5d','20d']){
      for(const f of ext.holdout[h].walk_forward_folds)
        assert(text.includes(pct(f.metrics.precision)),h+' walk-forward fold');
      assert(text.includes(pct(ext.holdout[h].walk_forward_aggregate.precision)),h+' aggregate');
      for(const f of Object.values(mu.factor_comparisons[h]))
        assert(text.includes(pct(f.full_minus_removed_precision)),h+' factor delta');
      assert(text.includes(pct(up.results[h].aggregate.precision)),h+' uptrend precision');
      assert(text.includes(pct(up.results[h].aggregate.base_rate)),h+' uptrend base');
      assert(text.includes(up.results[h].bonferroni_two_horizons_p.toFixed(2)),h+' p value');
    }
    assert(text.includes(readiness.status));
    assert(text.includes('研究版｜不可作為交易訊號'));
    assert(text.includes('未達顯著'));
    // Legacy operational dashboard must still populate from its own JSON.
    await page.waitForFunction(()=>document.getElementById('risk-count')?.textContent.includes('交易日'),{timeout:30000});
    assert(await page.locator('#risk-chart').innerHTML(),'legacy chart');
    assert(await page.locator('#risk-factors').innerText(),'legacy factors');
    assert(await page.locator('#cards .card').count()>=4,'legacy metric cards');
    assert.equal(await page.locator('#strategy-title').count(),0,'3C scenario removed');
    const snapshot=await read(page,'data.json');
    assert.equal(Object.hasOwn(snapshot,'strategy'),false,'3C strategy state removed');
    const crash = page.locator('#taiwan-crash-watch');
    await page.waitForFunction(()=>document.querySelector('.crash-research')?.dataset.status==='loaded');
    const watch = snapshot.taiwan_crash_watch;
    if (site || watch) {
      assert.equal(await crash.locator('article').count(),3,'selloff dashboard has three market phases');
      assert.equal(watch.schema_version,1);
      const tw = snapshot.metrics.taiex;
      if (Number.isFinite(tw.official_close)) {
        assert.equal(tw.provider,'TWSE','Taiwan headline uses the exchange close');
        assert.equal(tw.value,tw.official_close);
        assert.equal(tw.date,tw.official_close_date);
      }
      if (watch.market?.tse?.down_pct != null)
        assert((await crash.innerText()).includes(`${watch.market.tse.down}/${watch.market.tse.compared}`));
      if (watch.leverage?.five_day_pct != null)
        assert((await crash.innerText()).includes(watch.leverage.five_day_prior_date));
    } else {
      assert((await crash.locator('.crash-cards').textContent()).includes('暫時不可用'));
    }
    const premarketReport=site||fs.existsSync(path.join(DOCS,'taiwan_premarket_status.json'))
      ? await read(page,'taiwan_premarket_status.json'):null;
    if(premarketReport&&watch){
      assert.equal(premarketReport.capture_version,'premarket_capture_v2');
      await crash.getByRole('link',{name:'盤前留存與排程報告'}).waitFor({timeout:15000});
      assert((await crash.locator('article').first().innerText()).includes('獨立排程'));
      if(premarketReport.latest && premarketReport.state!=='audit_failed'){
        assert.equal(await crash.locator('article').first().getAttribute('data-premarket-date'),
          premarketReport.latest.date);
      }
    }
    if (site || watch?.credit) {
      const credit = crash.locator('.credit-pressure');
      const creditText = await credit.innerText();
      if (watch.credit.date === '2026-11-23') {
        assert(creditText.includes('原統計次日處分金額'));
        assert(creditText.includes('11/24 起追繳門檻調為 120%'));
        assert(!creditText.includes('應處分日（依交易日曆）'));
        assert.equal(await credit.getByRole('link', {name:'證交所追繳門檻公告'}).count(),1);
      } else {
        assert(creditText.includes('次一營業日應處分'));
      }
      if (watch.credit.date >= '2026-11-24') {
        assert(creditText.includes('低維持率戶數'));
        assert(creditText.includes('追繳門檻為 120%'));
      }
      assert(creditText.includes(watch.credit.date));
      assert.equal(watch.credit.maintenance_pct,snapshot.metrics.maint.value);
      const breadth = crash.locator('.trend-breadth');
      assert((await breadth.innerText()).includes('站上 20 日線'));
      assert((await breadth.innerText()).includes('站上 60 日線'));
      for (const market of ['tse','otc']) {
        const trend = watch.trend_breadth.markets[market];
        assert(Number.isFinite(trend.ma60.pct),market+' has a 60-day breadth statistic');
        assert((await breadth.innerText()).includes(trend.date));
      }
    }
    const breadthResearch = crash.locator('#breadth-research');
    await breadthResearch.locator('summary').click();
    await page.waitForFunction(()=>document.querySelector('.crash-breadth-research')?.dataset.status==='loaded');
    assert((await breadthResearch.innerText()).includes('加入廣度命中'));
    await crash.locator('summary').first().click();
    const validation = await read(page,'taiwan_crash_watch_validation.json');
    const comparison = validation.blocks[0].targets['1'];
    assert((await crash.innerText()).includes(`${comparison.multisource.hits}/${comparison.events}`));
    assert((await crash.innerText()).includes('11/20 盤前回放'));
    const market = page.locator('#market-analysis');
    await page.waitForFunction(()=>!document.getElementById('market-analysis').textContent.includes('正在核對'));
    if (site) {
      assert.equal(await market.locator('article').count(), 4);
      assert((await market.textContent()).includes('資料日'));
    }
    const marketQuality = await read(page,'quality.json');
    const ranking = await read(page,'foreign_cash_ranking.json');
    const usPanel=page.locator('#us-breadth-content');
    const breadthMetric=snapshot.metrics.breadth;
    if(breadthMetric?.breadth_version==='sp500_breadth_v1'){
      const qualified=marketQuality.metrics.breadth?.quality==='pass'&&
        marketQuality.snapshot_updated_at===snapshot.updated_utc;
      const current=breadthMetric.market_breadth;
      if(qualified){
        await page.waitForFunction(()=>document.querySelector('#us-breadth-content')?.dataset.status==='qualified');
        assert((await usPanel.innerText()).includes(current.date));
        assert((await usPanel.innerText()).includes('納入全球評分 10%'));
        const fifty=usPanel.locator('[data-risk-number="breadth-value"]');
        assert.equal(await fifty.textContent(),current.ma50.pct.toLocaleString('zh-TW',
          {minimumFractionDigits:2,maximumFractionDigits:2})+'%');
        assert((await usPanel.innerText()).includes(current.ma50.above+'／'+current.ma50.total));
        if(current.ma50.pct<=30){
          assert.equal(await fifty.evaluate(e=>getComputedStyle(e).color),'rgb(255, 153, 157)');
          assert.equal(await fifty.getAttribute('aria-describedby'),'market-risk-breadth-value');
          assert((await market.locator('#market-risk-breadth-value').textContent()).includes('不代表必然繼續下跌'));
        }
        if(current.ma50_change_5d_pp<=-10)
          assert.equal(await usPanel.locator('[data-risk-number="breadth-change5"]').evaluate(e=>getComputedStyle(e).color),'rgb(255, 153, 157)');
        // A data-quality failure must remove red readings and the claimed
        // factor eligibility; never mistake the retained old value for current.
        await page.evaluate(({snapshot, ranking})=>{
          window.renderUSMarketBreadth(snapshot,null);
          window.renderMarketAnalysis(snapshot,null,ranking);
        },{snapshot,ranking});
        assert((await usPanel.textContent()).includes('本輪不納入評分'));
        assert.equal(await usPanel.locator('.risk-number').count(),0);
        await page.evaluate(({snapshot,quality,ranking})=>{
          window.renderUSMarketBreadth(snapshot,quality);
          window.renderMarketAnalysis(snapshot,quality,ranking);
        },{snapshot,quality:marketQuality,ranking});
      }else{
        assert.notEqual(await usPanel.getAttribute('data-status'),'qualified');
      }
    }
    const officialTw = snapshot.metrics.taiex.official_sources?.tw_price;
    const datedOfficial = officialTw?.status === 'ok' && officialTw.date === snapshot.metrics.taiex.date &&
      marketQuality.metrics.taiex.quality === 'pass' &&
      marketQuality.snapshot_updated_at === snapshot.updated_utc;
    if (datedOfficial && Number.isFinite(officialTw.value) && Number.isFinite(officialTw.change_points)
        && snapshot.metrics.taiex.drawdown_pct >= 5) {
      // An intraday quote from another session must not overwrite the official
      // daily move in the dated drawdown explanation or hide a large move.
      await page.evaluate(({snapshot, quality, ranking}) => {
        const probe = structuredClone(snapshot);
        const official = probe.metrics.taiex.official_sources.tw_price;
        official.change_points = -official.value / 19;
        probe.taiwan_crash_watch.market = {
          mode: 'intraday', date: '2099-01-01', taiex_pct: 4.5
        };
        window.renderMarketAnalysis(probe, quality, ranking);
      }, {snapshot,quality:marketQuality,ranking});
      const drawdownNote = await market.locator('#market-risk-taiex-drawdown').textContent();
      assert(drawdownNote.includes('加權單日 -5%'));
      assert(!drawdownNote.includes('+4.5%'));
      const moveNote = await market.locator('#market-risk-taiex-change').textContent();
      assert(moveNote.includes('加權指數單日 -5%'));
      assert(moveNote.includes(officialTw.date));
      await page.evaluate(({snapshot, quality, ranking}) => window.renderMarketAnalysis(snapshot, quality, ranking),
        {snapshot,quality:marketQuality,ranking});
    }
    const close = watch?.market;
    if (close?.mode === 'close' && close.date === snapshot.metrics.taiex.date &&
        Math.abs(close.taiex_pct) >= 4 && marketQuality.metrics.taiex.quality === 'pass' &&
        marketQuality.snapshot_updated_at === snapshot.updated_utc) {
      const note = market.locator('#market-risk-taiex-change');
      assert((await note.textContent()).includes('單日漲跌幅絕對值達 4%'));
      assert((await note.textContent()).includes('下一交易日'));
      const numeric = crash.locator('[data-risk-number="taiex-change"]');
      assert.equal(await numeric.getAttribute('aria-describedby'),'market-risk-taiex-change');
      assert.equal(await numeric.evaluate(e=>getComputedStyle(e).color),'rgb(255, 153, 157)');
    }
    const qualifiedCash = marketQuality.metrics['inst.cash_inst'];
    const cash = watch?.leverage?.cash;
    const rankedSell = ranking.top.find(row => row.date === watch?.leverage?.date && row.net_twd === cash?.foreign_twd);
    if (rankedSell && ranking.end_date === rankedSell.date && qualifiedCash?.quality === 'pass' &&
        qualifiedCash.date === rankedSell.date && marketQuality.snapshot_updated_at === snapshot.updated_utc) {
      const note = market.locator('#market-risk-foreign-cash');
      assert((await note.textContent()).includes('第 ' + rankedSell.rank + ' 名'));
      assert((await note.textContent()).includes('期貨淨空'));
      const numeric = crash.locator('[data-risk-number="foreign-cash"]');
      assert.equal(await numeric.getAttribute('aria-describedby'),'market-risk-foreign-cash');
      assert.equal(await numeric.evaluate(e=>getComputedStyle(e).color),'rgb(255, 153, 157)');
    }
    await page.evaluate(snapshot => window.renderMarketAnalysis(snapshot, null), snapshot);
    assert.equal(await page.locator('#cards .risk-number, #taiwan-crash-watch .risk-number').count(),0);
    assert((await market.textContent()).includes('等待下一輪更新'));
    await page.evaluate(({snapshot, quality, ranking}) => window.renderMarketAnalysis(snapshot, quality, ranking),
      {snapshot,quality:marketQuality,ranking});
    const foreign = page.locator('#foreign-cash-ranking');
    await foreign.locator('select').waitFor();
    await page.waitForFunction(()=>!document.querySelector('#foreign-cash-ranking select').disabled);
    assert.equal(await foreign.locator('.foreign-top tr').count(),25);
    const events = foreign.locator('.foreign-events tr');
    assert.equal(await events.count(),12);
    const latest = ranking.entries.at(-1);
    assert((await events.first().textContent()).includes(latest.date));
    assert((await events.first().textContent()).includes('前 '));
    await foreign.locator('.foreign-next').click();
    assert((await events.first().textContent()).includes(ranking.entries.at(-13).date));
    await foreign.locator('select').selectOption('25');
    assert.equal(await foreign.locator('.foreign-events tr:not([data-rank="25"])').count(),0);
    assert.equal(await events.count(),Math.min(12,ranking.entries.filter(item=>item.rank===25).length));
    assert(await foreign.locator('.foreign-prev').isDisabled());
    await foreign.locator('select').selectOption('0');
    const buy = foreign.getByRole('button',{name:'買超前 25 名'});
    const sell = foreign.getByRole('button',{name:'賣超前 25 名'});
    assert.equal(await sell.getAttribute('aria-pressed'),'true');
    await foreign.locator('.foreign-window').fill('');
    await buy.click();
    assert.equal(await buy.getAttribute('aria-pressed'),'true');
    assert.equal(await sell.getAttribute('aria-pressed'),'false');
    assert.equal(await foreign.locator('.foreign-top tr').count(),25);
    const buyLeader = ranking.buy.top[0];
    const buyAmount = (buyLeader.net_twd / 1e8).toLocaleString('zh-TW',
      {minimumFractionDigits:2,maximumFractionDigits:2});
    assert.equal(await foreign.locator('.foreign-top tr').first().locator('td').nth(0).textContent(),
      '第1名 ' + buyLeader.date.replaceAll('-',''));
    assert.equal(await foreign.locator('.foreign-top tr').first().locator('td').nth(1).textContent(),
      '+' + buyAmount);
    assert((await events.first().textContent()).includes(ranking.buy.entries.at(-1).date));
    assert.equal(await events.first().locator('td').count(),3);
    assert(await foreign.locator('.foreign-window').isHidden());
    await foreign.locator('select').selectOption('1');
    assert.equal(await events.count(),Math.min(12,ranking.buy.entries.filter(item=>item.rank===1).length));
    assert.equal(await foreign.locator('.foreign-events tr:not([data-rank="1"])').count(),0);
    await foreign.locator('select').selectOption('0');
    await sell.click();
    assert((await events.first().textContent()).includes(latest.date));
    assert.equal(await events.first().locator('td').count(),4);
    await foreign.locator('.foreign-window').fill('5');
    const before=await page.locator('#p203-research').innerText();
    await page.selectOption('#risk-series','global');
    await page.selectOption('#risk-range','60');
    assert(await page.locator('#risk-chart').innerHTML(),'legacy interaction');
    assert.equal(await page.locator('#p203-research').innerText(),before,'research panel isolation');
    const dashboard=await read(page,'risk_dashboard.json');
    const archive=await read(page,'global_history.json');
    const counts=await page.locator('#data-integrity').textContent();
    assert(counts.includes(dashboard.valid_historical_scores+' / '+dashboard.historical_sessions));
    assert(counts.includes(archive.valid_scores+' / '+archive.sessions));
    assert.equal(await page.locator('#global-score').textContent(),(dashboard.global.score?.toFixed(1)??'—'));
    if(dashboard.global.model_id==='global_breadth_v3'){
      const g=dashboard.global;
      assert.equal(g.coverage,g.components.filter(c=>c.eligible).reduce((n,c)=>n+c.weight,0)/100);
      const b=g.components.find(c=>c.metric==='breadth');
      assert.equal(b.weight,10);
      assert.equal(b.eligible,marketQuality.metrics.breadth?.quality==='pass');
      if(b.eligible){
        assert.equal(b.raw_value,breadthMetric.value);
        assert.equal(b.signal,Math.round((100-b.raw_value)*100)/100);
      }
      assert.equal(archive.model_id,'global_breadth_v3_descriptive');
      assert.equal(archive.breadth_eligible_sessions,archive.records.filter(r=>r.components.some(c=>c.metric==='breadth'&&c.eligible)).length);
      assert.equal(archive.full_coverage_scores,archive.records.filter(r=>r.coverage===1&&Number.isFinite(r.score)).length);
      assert(dashboard.global_history.every(r=>r.model_id==='global_breadth_v3'));
      assert(dashboard.global_legacy_history.every(r=>r.model_id==='global_rate_v2'));
      if(dashboard.global_legacy_history.length){
        await page.selectOption('#risk-series','global_legacy');
        assert((await page.locator('#risk-chart-note').textContent()).includes('與 v3 分開'));
      }
    }
    assert.equal(await page.locator('#taiwan-score').textContent(),(dashboard.taiwan.latest_research?.score?.toFixed(1)??'—'));
    if(readiness.status==='BLOCKED')assert.equal(await page.locator('#formal-score').textContent(),'尚未符合條件');
    const v2Proof=readiness.checks.find(c=>c.id==='current_forecast');
    const authProof=readiness.checks.find(c=>c.id==='authorization');
    const scope='historical_validation_risk_display_only';
    assert.equal(readiness.production_scoring_authorized,authProof.passed);
    assert.equal(readiness.independent_validation_passed,false);
    assert.equal(readiness.live_trading_authorized,false);
    assert.equal(dashboard.taiwan.formal_scoring_authorized,authProof.passed);
    assert.equal(dashboard.taiwan.independent_validation_passed,false);
    assert.equal(dashboard.taiwan.live_trading_authorized,false);
    if(authProof.passed){
      const raw=site?await (await page.request.get(new URL('production_model_authorization.json',site).href)).body():
        fs.readFileSync(path.join(DOCS,'production_model_authorization.json'));
      const manifest=JSON.parse(raw);
      assert.equal(require('node:crypto').createHash('sha256').update(raw).digest('hex'),authProof.authorization_sha256);
      assert.equal(manifest.authorization_scope,scope);
      assert.equal(manifest.independent_validation_passed,false);
      assert.equal(manifest.live_trading_authorized,false);
      assert.equal(await page.locator('#gate-checks a[href="production_model_authorization.json"]').count(),1);
    }
    const v2Check=page.locator('#gate-checks [data-check-id="current_forecast"]');
    assert.equal(v2Proof.forecast_version,'warmstart_v2');
    assert.equal(dashboard.taiwan.quality_gate.warmstart_protocol_sha256,readiness.warmstart_protocol_sha256);
    assert.equal(await v2Check.count(),1,'V2 gate is visible');
    const v2Row=v2Proof.passed?dashboard.warmstart_prospective_history.find(r=>r.forecast_sha256===v2Proof.forecast_sha256):null;
    if(v2Proof.passed){
      assert(v2Row,'V2 proof must refer to an actual forecast, not the old series');
      assert.equal(v2Row.date,v2Proof.forecast_session);
      assert.equal(v2Row.next_session,v2Proof.next_session);
      assert.equal(v2Row.score,v2Proof.score);
      assert.equal(v2Row.inputs_sha256,v2Proof.inputs_sha256);
      assert.equal(v2Row.created_at_utc,v2Proof.created_at_utc);
      if(Date.now()<Date.parse(v2Proof.valid_until_taipei)){
        const value=await v2Check.innerText();
        assert(value.includes('通過')&&value.includes(v2Row.date)&&value.includes(v2Row.next_session)&&value.includes('實際留存'));
        if(readiness.status==='PASS'){
          assert(authProof.passed);
          assert.equal(await page.locator('#formal-score').textContent(),v2Row.score.toFixed(1));
          assert((await page.locator('#risk-gate').textContent()).includes('PASS（歷史驗證授權）'));
          assert((await page.locator('#formal-reason').textContent()).includes('獨立前瞻驗證未完成'));
          assert.equal((await page.locator('#formal-score').getAttribute('class')||'').includes('risk-number'),
            v2Row.score>=dashboard.taiwan.research_threshold);
        }
      }else assert((await v2Check.innerText()).includes('待更新'));
    }else assert((await v2Check.innerText()).includes('待完成'));
    await page.selectOption('#risk-series','global_archive');
    assert.equal(await page.locator('#risk-chart svg').count(),1);
    await page.selectOption('#risk-series','forward');
    if(!dashboard.prospective_history.some(row=>Number.isFinite(row.score))){
      assert(await page.locator('#risk-date').isDisabled());
      assert((await page.locator('#risk-chart').textContent()).includes('尚無'));
    }
    const warm=site||fs.existsSync(path.join(DOCS,'warmstart_forward_status.json'))?await read(page,'warmstart_forward_status.json'):null;
    await page.waitForFunction(()=>document.getElementById('forward-health')?.textContent!=='讀取中…');
    if(warm){
      assert.equal(warm.research_use_requires_forward_validation,false);
      assert.equal(warm.production_scoring_authorized,false);
      assert.equal(warm.independent_validation_passed,false);
    }
    if(warm&&warm.status!=='audit_failed'){
      assert.equal(dashboard.warmstart_prospective_history.length,warm.predictions);
      const progress=await page.locator('#warmstart-progress').innerText();
      for(const horizon of ['5d','20d']){
        assert(progress.includes(horizon.replace('d',' 日')+'成熟樣本：'+warm.horizons[horizon].nonoverlapping.samples+'／30'));
      }
      assert(progress.includes('研究版使用：不需等待成熟樣本'));
      await page.selectOption('#risk-series','forward_v2');
      if(dashboard.warmstart_prospective_history.length===1){
        assert((await page.locator('#risk-chart').textContent()).includes('1 筆已留存'));
      }
    }
    if(warm&&['prospective_research_warmstart','historical_warmstart_research'].includes(dashboard.taiwan.latest_research?.status)){
      assert.equal(await page.locator('#taiwan-score').getAttribute('class').then(s=>(s||'').includes('risk-number')),
        dashboard.taiwan.latest_research.score>=dashboard.taiwan.research_threshold);
    }
    await page.selectOption('#risk-series','taiwan');
    await page.setViewportSize({width:360,height:800});
    await buy.click();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'mobile viewport overflow');
    await sell.click();
    assert.equal(await page.locator('#risk-chart svg').count(),1);
    assert.deepEqual(errors,[],'JS exceptions after interaction');
    assert.deepEqual(failed,[],'failed requests after interaction');
    await page.screenshot({path:path.join(ROOT,'p203_browser_acceptance.png'),fullPage:true});
    // Simulate an unavailable snapshot and confirm the normal refresh recovers.
    const testPage=await browser.newPage();
    await testPage.clock.install();
    testPage.on('pageerror',e=>errors.push(e.message));
    await testPage.goto(site||'http://127.0.0.1:8765/',{waitUntil:'networkidle'});
    await testPage.waitForFunction(()=>!document.querySelector('#risk-series').disabled);
    await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:{schema_version:1}}));
    await testPage.route('**/data.json?*',route=>route.fulfill({status:503}));
    await testPage.clock.fastForward(61000);
    await testPage.waitForFunction(()=>document.querySelector('#risk-error').textContent.includes('格式不一致'));
    assert(await testPage.locator('#risk-series').isDisabled());
    assert.equal(await testPage.locator('#global-score').textContent(),'—');
    await testPage.waitForFunction(()=>document.querySelectorAll('#cards .card').length===0);
    assert((await testPage.locator('#alerts').textContent()).includes('不可用'));
    assert.equal(await testPage.locator('#market-analysis article').count(),0);
    assert.equal(await testPage.locator('#taiwan-crash-watch article').count(),0);
    assert((await testPage.locator('.crash-cards').textContent()).includes('暫時不可用'));
    assert.equal(await testPage.locator('#p203-research').getAttribute('data-status'),'loaded');
    await testPage.unroute('**/risk_dashboard.json?*');
    await testPage.unroute('**/data.json?*');
    await testPage.clock.fastForward(61000);
    await testPage.waitForFunction(()=>!document.querySelector('#risk-series').disabled);
    await testPage.waitForFunction(()=>document.querySelectorAll('#cards .card').length>=4);
    assert.equal(await testPage.locator('#taiwan-crash-watch article').count(),watch ? 3 : 0);
    // Simulate an old/partial deploy where the new forward-only sequence
    // has not arrived yet. The historical research must remain usable.
    const priorBundle=structuredClone(dashboard);
    delete priorBundle.warmstart_prospective_history;
    await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:priorBundle}));
    await testPage.clock.fastForward(61000);
    await testPage.waitForFunction(()=>document.getElementById('data-integrity')?.textContent.includes('新版前瞻序列尚未同步或無效'));
    assert.equal(await testPage.locator('#risk-series').isDisabled(),false);
    assert.equal(await testPage.locator('#global-score').textContent(),(dashboard.global.score?.toFixed(1)??'—'));
    assert(await testPage.locator('#risk-chart svg').count());
    await testPage.unroute('**/risk_dashboard.json?*');
    await testPage.clock.fastForward(61000);
    if(dashboard.warmstart_prospective_history)await testPage.waitForFunction(()=>document.getElementById('data-integrity')?.textContent.includes('新版前瞻序列格式一致'));
    // Browser-only hypothetical authorization: a matching V2 record can be
    // shown, but stale or missing evidence can never become a formal score.
    // No repository authorization or forecast is created by this test.
    if(v2Row){
      const hypothetical=structuredClone(dashboard);
      const issued=Date.parse(v2Row.created_at_utc);
      const g=hypothetical.taiwan.quality_gate;
      g.status='PASS';g.blockers=[];
      g.evaluated_at_utc=new Date(issued+1000).toISOString();
      g.checks.forEach(c=>c.passed=true);
      const authHash='a'.repeat(64), basis='historical_expanding_window';
      Object.assign(g,{production_scoring_authorized:true,authorization_scope:scope,
        authorization_sha256:authHash,validation_basis:basis,independent_validation_passed:false,
        live_trading_authorized:false});
      Object.assign(g.checks.find(c=>c.id==='authorization'),{authorization_scope:scope,
        authorization_sha256:authHash,authorized_at_utc:new Date(issued+500).toISOString(),
        validation_basis:basis,independent_validation_passed:false,source_release_minute_certified:false,
        full_model_backtest_authorized:false,live_trading_authorized:false,threshold_changes_authorized:false});
      hypothetical.formal_model_status='PASS';
      Object.assign(hypothetical.taiwan,{status:'authorized_scoped_historical',formal_model_validated:true,
        score:v2Row.score,as_of:v2Row.date,reason:'',formal_target_session:v2Row.next_session,
        formal_forecast_sha256:v2Row.forecast_sha256,components:v2Row.components,
        formal_scoring_authorized:true,formal_scoring_scope:scope,formal_authorization_sha256:authHash,
        formal_validation_basis:basis,independent_validation_passed:false,live_trading_authorized:false});
      await testPage.clock.setFixedTime(new Date(issued+2000));
      await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:hypothetical}));
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(score=>document.getElementById('formal-score').textContent===score,v2Row.score.toFixed(1));
      const overbroad=structuredClone(hypothetical);
      overbroad.taiwan.formal_scoring_scope='unrestricted';
      await testPage.unroute('**/risk_dashboard.json?*');
      await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:overbroad}));
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(()=>document.querySelector('#gate-checks [data-check-id="authorization"]')?.textContent.includes('範圍不符'));
      assert.equal(await testPage.locator('#formal-score').textContent(),'尚未符合條件');
      await testPage.unroute('**/risk_dashboard.json?*');
      await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:hypothetical}));
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(score=>document.getElementById('formal-score').textContent===score,v2Row.score.toFixed(1));
      await testPage.clock.setFixedTime(new Date(v2Proof.valid_until_taipei));
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(()=>document.getElementById('formal-score').textContent==='尚未符合條件');
      const orphan=structuredClone(hypothetical);
      delete orphan.warmstart_prospective_history;
      await testPage.unroute('**/risk_dashboard.json?*');
      await testPage.route('**/risk_dashboard.json?*',route=>route.fulfill({status:200,json:orphan}));
      await testPage.clock.setFixedTime(new Date(issued+2000));
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(()=>document.getElementById('data-integrity')?.textContent.includes('新版前瞻序列尚未同步或無效'));
      assert.equal(await testPage.locator('#formal-score').textContent(),'尚未符合條件');
      await testPage.unroute('**/risk_dashboard.json?*');
      await testPage.clock.setFixedTime(new Date());
      await testPage.clock.fastForward(61000);
      await testPage.waitForFunction(()=>document.getElementById('data-integrity')?.textContent.includes('新版前瞻序列格式一致'));
      if(readiness.status==='BLOCKED')assert.equal(await testPage.locator('#formal-score').textContent(),'尚未符合條件');
    }
    // Independent premarket publication must win over the older data.json
    // signal, show triggered readings in red, and reject a future timestamp.
    // These are browser-only fixtures and are never persisted observations.
    if(watch){
      await testPage.clock.setFixedTime(new Date('2026-12-18T07:54:00+08:00'));
      const legacy={...watch,date:'2026-12-17',premarket:{
        status:'clear',date:'2026-12-09',captured_at:'2026-12-09T07:31:00+08:00'}};
      const record={capture_version:'premarket_capture_v2',rule_version:'taiwan-selloff-v1',
        status:'alert',date:'2026-12-18',captured_at:'2026-12-18T05:24:00+08:00',
        target_open_taipei:'2026-12-18T09:00:00+08:00',capture_deadline_taipei:'2026-12-18T08:57:00+08:00',
        taiwan:{date:'2026-12-17',prior_day_pct:-4,drawdown_20_pct:-7},us_date:'2026-12-17',
        sox:{value:-3},tsm:{value:-3}};
      const probe={schema_version:1,capture_version:'premarket_capture_v2',state:'captured',
        target_session:'2026-12-18',today:'2026-12-18',today_trading_day:true,
        earliest_eligible_at_taipei:'2026-12-18T05:15:00+08:00',
        capture_deadline_taipei:record.capture_deadline_taipei,latest:record};
      await testPage.evaluate(({legacy,probe})=>window.renderTaiwanCrashWatch(legacy,probe),{legacy,probe});
      const pm=testPage.locator('#taiwan-crash-watch article').first();
      assert.equal(await pm.getAttribute('data-premarket-date'),'2026-12-18');
      assert((await pm.innerText()).includes('今日盤前符合警戒條件'));
      assert((await pm.innerText()).includes('實際擷取 2026-12-18 05:24'));
      assert.equal(await pm.locator('strong.premarket-triggered').count(),3);
      assert.equal(await pm.locator('strong.premarket-triggered').first().evaluate(e=>getComputedStyle(e).color),'rgb(255, 153, 157)');
      assert((await pm.innerText()).includes('警戒不代表必然大跌'));
      const bad={...probe,latest:{...record,captured_at:'2026-12-18T09:01:00+08:00'}};
      await testPage.evaluate(({legacy,bad})=>window.renderTaiwanCrashWatch(legacy,bad),{legacy,bad});
      assert.equal(await pm.getAttribute('data-premarket-date'),'2026-12-09');
      assert((await pm.innerText()).includes('等候今日盤前資料'));
      assert.equal(await pm.locator('strong.premarket-triggered').count(),0);
    }
    assert.deepEqual(errors,[],'JS exceptions after recovery');
    console.log(JSON.stringify({status:'PASS',research_json_checks:true,legacy_dashboard:true,controls:true,
      formal_gate:readiness.status,scoped_authorization:authProof.passed,formal_restrictions_verified:true,
      premarket_independent:true,us_breadth_checks:true,js_errors:errors,failed_requests:failed,screenshot:'p203_browser_acceptance.png'}));
  }finally{if(browser)await browser.close();server?.kill('SIGTERM');}
})().catch(e=>{console.error(e);process.exitCode=1;});
