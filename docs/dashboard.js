/* Research and operational scores have separate provenance and histories. */
(() => {
  const el=id=>document.getElementById(id), esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=v=>Number.isFinite(v)?v.toFixed(1):'—';
  const names={hy:'高收益債利差',ig:'投資級債利差',vix:'VIX',indices:'Nasdaq 100 回撤',nfci:'金融情勢',us10y:'美國十年債',breadth:'S&P 500 站上50日線'};
  let data,globalArchive=null,loading=false;
  const hashKey='storage/phase4_publication_aware_panel.json';
  const validScore=value=>Number.isFinite(value)&&value>=0&&value<=100;
  const validSeries=rows=>Array.isArray(rows)&&rows.every((row,i)=>
    Number.isFinite(Date.parse(row?.date))&&(i===0||Date.parse(row.date)>Date.parse(rows[i-1].date))&&
    (row.score===null||validScore(row.score))&&Array.isArray(row.components)&&row.components.every(c=>c&&typeof c.metric==='string'));
  const countsMatch=(rows,total,valid)=>rows.length===total&&rows.filter(r=>validScore(r.score)).length===valid;
  function integrity(items){
    el('data-integrity').replaceChildren(...items.map(text=>{
      const item=document.createElement('li');
      item.textContent=text;
      return item;
    }));
  }
  function clearScores(){
    el('taiwan-score').classList.remove('risk-number');
    el('formal-score').classList.remove('risk-number');
    data=null;
    for(const id of ['global-score','taiwan-score','formal-score'])el(id).textContent='—';
    for(const id of ['global-score-info','global-score-date','taiwan-score-info','taiwan-score-date',
      'formal-reason','gate-checks','risk-chart','risk-chart-note','risk-factors','risk-limitations','risk-date'])el(id).replaceChildren();
    for(const id of ['risk-series','risk-range','risk-date'])el(id).disabled=true;
    el('risk-gate').textContent='正式模型狀態無法確認';
    el('risk-gate').classList.add('warn');
    el('risk-count').textContent='評分資料不可用';
  }
  function factors(list){return '<table><thead><tr><th>風險因子</th><th>強度 / 100</th><th>貢獻分數</th><th>有效權重</th></tr></thead><tbody>'+list.map(c=>'<tr><td>'+esc(c.label||names[c.metric]||c.metric)+(c.metric==='breadth'&&c.eligible&&Number.isFinite(c.raw_value)?'<div class="muted small">'+esc(c.raw_value.toFixed(2)+'%｜'+(c.observed_date||'')+'｜'+(c.source||''))+'</div>':'')+(c.eligible?'':'<div class="muted small">'+esc(c.reason==='signal_not_yet_calibrated'?'尚未校準':c.reason==='quality_gate_not_passed'?'品質門檻未通過':c.reason)+'</div>')+'</td><td>'+num(c.signal)+'</td><td>'+num(c.contribution)+'</td><td>'+(c.eligible?num(c.effective_weight!=null?c.effective_weight*100:c.weight/data.global.coverage)+'%':'—')+'</td></tr>').join('')+'</tbody></table>';}
  function chart(rows,threshold){
    const points=rows.filter(r=>Number.isFinite(r.score));
    if(!points.length)return '<p class="muted">此期間尚無符合品質條件的分數，缺值不以零分替代。</p>';
    if(points.length===1)return '<p class="muted">目前只有 1 筆已留存分數（'+esc(points[0].date)+'：'+num(points[0].score)+'）。累積第二筆後顯示趨勢。</p>';
    const width=960,height=260,left=44,right=12,top=18,bottom=34;
    const times=rows.map(r=>Date.parse(r.date)), start=Math.min(...times),end=Math.max(...times);
    const x=r=>left+(Date.parse(r.date)-start)/(end-start||1)*(width-left-right), y=v=>top+(100-v)/100*(height-top-bottom);
    let paths=[],segment=[];
    rows.forEach(r=>{if(Number.isFinite(r.score)){segment.push(`${x(r)},${y(r.score)}`);}else if(segment.length){paths.push(segment);segment=[];}});if(segment.length)paths.push(segment);
    return '<svg viewBox="0 0 960 260" role="img" aria-label="風險分數歷史趨勢，縱軸零至一百分">'+[0,25,50,75,100].map(v=>`<line x1="${left}" x2="948" y1="${y(v)}" y2="${y(v)}" stroke="#2d3b56"/><text x="5" y="${y(v)+4}" fill="#a7b5ce" font-size="12">${v}</text>`).join('')+(threshold==null?'':`<line x1="${left}" x2="948" y1="${y(threshold)}" y2="${y(threshold)}" stroke="#ffd181" stroke-dasharray="6 5"/>`)+paths.map(p=>`<polyline fill="none" stroke="#6ce2ce" stroke-width="2" points="${p.join(' ')}"/>`).join('')+points.map(r=>`<circle cx="${x(r)}" cy="${y(r.score)}" r="2" fill="#6ce2ce"><title>${esc(r.date)}：${num(r.score)}</title></circle>`).join('')+`<text x="44" y="250" fill="#a7b5ce" font-size="12">${esc(rows[0].date.slice(0,10))}</text><text x="948" y="250" text-anchor="end" fill="#a7b5ce" font-size="12">${esc(rows[rows.length-1].date.slice(0,10))}</text></svg>`;
  }
  function renderHistory(){
    if(!data)return;
    const kind=el('risk-series').value;
    const selected=el('risk-date').value;
    let rows=kind==='global_archive'?(globalArchive?.records||[]):kind==='global'?data.global_history:kind==='global_legacy'?data.global_legacy_history:kind==='forward_v2'?data.warmstart_prospective_history:kind==='forward'?data.prospective_history:data.taiwan_history;
    const limit=el('risk-range').value;
    if(limit!=='all')rows=rows.slice(-Number(limit));
    el('risk-chart').innerHTML=chart(rows,kind.startsWith('global')?null:data.taiwan.research_threshold);
    el('risk-chart-note').textContent=kind==='global_archive'?(globalArchive?'三年描述性重建：'+globalArchive.valid_scores+' / '+globalArchive.sessions+' 筆有效分數；'+
      (Number.isInteger(globalArchive.breadth_eligible_sessions)?'市場廣度 '+globalArchive.breadth_eligible_sessions+' / '+globalArchive.sessions+'，100% 覆蓋 '+globalArchive.full_coverage_scores+' 筆；':'舊版重建，尚未補入廣度；')+
      '按觀測日配對，可能包含後續修訂，非當時已知訊號。歷史與每日來源分開，不與實際留存紀錄混接。':'全球歷史資料無法取得，不能視為零風險。'):kind==='global'?'按實際執行時間留存；v3 的市場廣度與既有風險因子同時計分，不將舊版或事後重建混入。':kind==='global_legacy'?'全球 v2 舊版實際留存，市場廣度未納入；與 v3 分開。':kind==='forward_v2'?'新版前瞻：只顯示下一交易日開盤前實際留存的預測，與歷史補暖分開；缺資料不補發。':kind==='forward'?'舊版首次觀測前瞻封存；不與新版混合統計。':'歷史重建使用凍結的全期間參考分布；不是無前視回測或前瞻績效。虛線為研究門檻 '+data.taiwan.research_threshold+'。';
    el('risk-date').innerHTML=rows.filter(r=>Number.isFinite(r.score)).slice().reverse().map(r=>'<option value="'+esc(r.date)+'">'+esc(r.date)+'</option>').join('');
    el('risk-date').disabled=!el('risk-date').options.length;
    if([...el('risk-date').options].some(option=>option.value===selected))el('risk-date').value=selected;
    el('risk-date').onchange=()=>showDetail(rows);
    showDetail(rows);
  }
  function showDetail(rows){const row=rows.find(r=>r.date===el('risk-date').value);el('risk-factors').innerHTML=row?'<p class="small muted">所選日期：'+esc(row.date)+(row.signal_date?'｜訊號資料日：'+esc(row.signal_date):'')+'｜分數 '+num(row.score)+'</p>'+factors(row.components||[]):'<p class="muted">尚無可檢視的因子紀錄。</p>';}
  async function load(){
    if(loading)return;
    loading=true;
    try{
      const [dashboard,archive,calibration,pit,quality]=await Promise.allSettled(
        ['risk_dashboard.json','global_history.json','calibration.json','pit_full_replay_audit.json','quality.json'].map(getRadarData)
      );
      const next=dashboard.value;
      if(next?.schema_version!==1||!Number.isFinite(Date.parse(next.generated_at))||
        !next.global||!next.taiwan||!Array.isArray(next.limitations)||
        !validSeries(next.taiwan_history)||!validSeries(next.global_history)||!validSeries(next.prospective_history)||
        !countsMatch(next.taiwan_history,next.historical_sessions,next.valid_historical_scores)){
        throw new Error('評分檔缺失或歷史日期、筆數、分數格式不一致');
      }
      // New forward evidence may arrive a deployment later than the rest of
      // the bundle. Quarantine only that optional series; never block the
      // already verified historical research or the global dashboard.
      const warmstartSeriesValid=validSeries(next.warmstart_prospective_history);
      if(!warmstartSeriesValid){
        next.warmstart_prospective_history=[];
        if(['prospective_research_warmstart','historical_warmstart_research'].includes(next.taiwan.latest_research?.status)){
          next.taiwan.latest_research=next.taiwan_history.filter(r=>validScore(r.score)).at(-1)||null;
        }
      }
      const legacyGlobalValid=validSeries(next.global_legacy_history);
      if(!legacyGlobalValid)next.global_legacy_history=[];
      const legacyOption=el('risk-series').querySelector('option[value="global_legacy"]');
      if(legacyOption)legacyOption.disabled=!legacyGlobalValid||!next.global_legacy_history.length;
      if(!legacyGlobalValid&&el('risk-series').value==='global_legacy')el('risk-series').value='global';
      const liveOption=el('risk-series').querySelector('option[value="global"]');
      if(liveOption)liveOption.textContent=next.global.model_id==='global_breadth_v3'?'全球 · v3 已留存分數':'全球 · 舊版已留存（待 v3 更新）';
      const candidate=archive.value;
      globalArchive=candidate?.schema_version===1&&candidate.model_id===next.global.model_id+'_descriptive'&&validSeries(candidate.records)&&
        countsMatch(candidate.records,candidate.sessions,candidate.valid_scores)&&
        candidate.input_sha256?.[hashKey]===next.source_panel_sha256?candidate:null;
      const matchedCalibration=calibration.value?.source_panel_sha256===next.source_panel_sha256&&
        calibration.value?.historical_sessions===next.historical_sessions&&
        calibration.value?.valid_historical_scores===next.valid_historical_scores;
      const matchedPit=pit.value?.input_sha256?.[hashKey]===next.source_panel_sha256&&
        pit.value?.sessions===next.historical_sessions&&pit.value?.mismatch_count===0;
      const summary=quality.value?.summary;
      integrity([
        '評分產出時間（UTC）：'+next.generated_at,
        '台灣重建：'+next.valid_historical_scores+' / '+next.historical_sessions+' 筆有效，'+
          (next.historical_sessions-next.valid_historical_scores)+' 筆無分數',
        globalArchive?'全球重建：'+globalArchive.valid_scores+' / '+globalArchive.sessions+' 筆有效'+
          (Number.isInteger(globalArchive.breadth_eligible_sessions)?'；廣度 '+globalArchive.breadth_eligible_sessions+' / '+globalArchive.sessions+'；100% 完整 '+globalArchive.full_coverage_scores+' 筆':''):'全球重建檔無法讀取或與本次評分版本不一致',
        matchedCalibration?'台灣校準版本與有效筆數一致':'台灣校準報告缺失或與本次評分版本不一致',
        warmstartSeriesValid?'新版前瞻序列格式一致':'新版前瞻序列尚未同步或無效；歷史研究獨立顯示',
        matchedPit?'PIT 內部重播：'+pit.value.checks+' 個位置，0 項不一致':'PIT 重播報告缺失、版本不一致或檢出差異',
        summary?'市場品質（'+quality.value.evaluated_at+' UTC）：'+summary.pass+' 通過、'+summary.caution+' 待查、'+summary.blocked+' 排除':'市場資料品質報告無法取得'
      ]);
      data=next;
      el('risk-series').disabled=false;
      el('risk-range').disabled=false;
    const g=data.global,t=data.taiwan.latest_research;
    el('global-score').textContent=num(validScore(g.score)?g.score:null);el('global-score-info').textContent='品質覆蓋 '+num(g.coverage*100)+'%｜最低 '+num(g.min_coverage*100)+'%'+(g.model_id==='global_breadth_v3'?'｜v3 '+g.components.filter(c=>c.eligible).length+'/7 因子':'｜舊版');
    el('global-score-date').textContent='資料擷取：'+(g.as_of||'未知');
    el('taiwan-score').textContent=num(validScore(t?.score)?t.score:null);el('taiwan-score-info').textContent=t?'評分日 '+t.date+'｜訊號日 '+t.signal_date:'等待合格資料';
    const localTime=value=>new Intl.DateTimeFormat('zh-TW',{timeZone:'Asia/Taipei',dateStyle:'short',timeStyle:'short'}).format(new Date(value));
    el('taiwan-score-date').textContent=!t?'':t.status==='prospective_research_warmstart'?'新版前瞻 · 實際留存 '+localTime(t.created_at_utc)+'｜下一交易日 '+t.next_session:t.status==='historical_warmstart_research'?'歷史補暖研究分數 · 非事前預測':t.status==='prospective_research'?'已留存舊版前瞻研究預測':'歷史重建分數 · 非今日訊號';
    const warmResearch=t?.status==='prospective_research_warmstart'||t?.status==='historical_warmstart_research';
    const researchAlert=warmResearch&&validScore(t.score)&&t.score>=data.taiwan.research_threshold;
    el('taiwan-score').classList.toggle('risk-number',!!researchAlert);
    if(warmResearch){
      el('taiwan-score-info').textContent+='｜歷史暖機 '+t.warmup_sessions+'/23';
      if(researchAlert)el('taiwan-score-date').textContent+='｜超過研究警戒門檻 '+num(data.taiwan.research_threshold)+'，非下跌機率';
    }
    const gate=data.taiwan.quality_gate;
    const proof=gate?.checks?.find(c=>c.id==='current_forecast');
    const auth=gate?.checks?.find(c=>c.id==='authorization');
    const now=Date.now(), published=Date.parse(gate?.evaluated_at_utc);
    const issued=Date.parse(proof?.created_at_utc), deadline=Date.parse(proof?.capture_deadline_taipei),
      expiry=Date.parse(proof?.valid_until_taipei);
    const sha256=value=>typeof value==='string'&&/^[0-9a-f]{64}$/.test(value);
    const row=warmstartSeriesValid&&proof?.passed===true&&sha256(proof.forecast_sha256)&&
      sha256(proof.inputs_sha256)&&sha256(proof.protocol_sha256)&&sha256(proof.retained_evidence_sha256)&&
      sha256(proof.calendar_sha256)&&gate.warmstart_protocol_sha256===proof.protocol_sha256&&
      data.warmstart_prospective_history.find(r=>r.status==='prospective_research_warmstart'&&
        r.forecast_version==='warmstart_v2'&&proof.forecast_version===r.forecast_version&&
        r.forecast_sha256===proof.forecast_sha256&&r.inputs_sha256===proof.inputs_sha256&&
        r.protocol_sha256===proof.protocol_sha256&&r.created_at_utc===proof.created_at_utc&&
        r.date===proof.forecast_session&&r.next_session===proof.next_session&&
        r.capture_deadline_taipei===proof.capture_deadline_taipei&&r.github_run_id===proof.github_run_id&&
        r.valid_factors===proof.valid_factors&&validScore(r.score)&&r.score===proof.score);
    // The next-session issuance deadline is not the display expiry. Across
    // weekends and exchange holidays the same real prediction stays current
    // until the next official close-report cutoff; never roll dates forward.
    const current=!!row&&issued<deadline&&issued<=published&&published<=now&&now<expiry&&deadline<expiry;
    const ids=['publication','calendar','validation','authorization','current_forecast'];
    const scope='historical_validation_risk_display_only';
    const authorized=auth?.passed===true&&auth.authorization_scope===scope&&
      gate.production_scoring_authorized===true&&gate.authorization_scope===scope&&
      gate.validation_basis==='historical_expanding_window'&&auth.validation_basis===gate.validation_basis&&
      sha256(auth.authorization_sha256)&&gate.authorization_sha256===auth.authorization_sha256&&
      data.taiwan.formal_scoring_authorized===true&&data.taiwan.formal_scoring_scope===scope&&
      data.taiwan.formal_authorization_sha256===auth.authorization_sha256&&
      data.taiwan.formal_validation_basis===gate.validation_basis&&Date.parse(auth.authorized_at_utc)<=published&&
      published<=now&&auth.independent_validation_passed===false&&
      auth.live_trading_authorized===false&&auth.source_release_minute_certified===false&&
      auth.full_model_backtest_authorized===false&&auth.threshold_changes_authorized===false&&
      gate.independent_validation_passed===false&&gate.live_trading_authorized===false&&
      data.taiwan.independent_validation_passed===false&&data.taiwan.live_trading_authorized===false;
    const formal=current&&authorized&&data.formal_model_status==='PASS'&&gate.status==='PASS'&&gate.checks?.length===ids.length&&
      ids.every(id=>gate.checks.some(c=>c.id===id&&c.passed===true))&&
      data.taiwan.formal_model_validated===true&&data.taiwan.as_of===row.date&&
      data.taiwan.formal_target_session===row.next_session&&data.taiwan.formal_forecast_sha256===row.forecast_sha256&&
      data.taiwan.score===row.score;
    el('risk-gate').textContent='正式模型 '+(formal?'PASS（歷史驗證授權）':data.formal_model_status==='BLOCKED'?'BLOCKED':'資料待更新');
    el('risk-gate').classList.toggle('warn',!formal);
    el('formal-score').textContent=formal?num(data.taiwan.score):'尚未符合條件';
    const formalAlert=formal&&validScore(data.taiwan.research_threshold)&&data.taiwan.score>=data.taiwan.research_threshold;
    el('formal-score').classList.toggle('risk-number',!!formalAlert);
    el('formal-reason').textContent=formal?'預測資料日 '+row.date+'｜目標交易日 '+row.next_session+
      '｜歷史驗證授權，獨立前瞻驗證未完成；非下跌機率或交易訊號。'+
      (formalAlert?' 達歷史研究警戒門檻 '+num(data.taiwan.research_threshold)+'，留意市場風險。':''):
      (authorized?'限定授權有效，尚待本次合格 V2 分數。':'尚未核對有效限定授權。')+
      (data.taiwan.reason?'｜'+data.taiwan.reason:'')+'｜最近關卡日期 '+(gate?.evaluated_for_date||'未知');
    const gateDetails=c=>{
      if(c.id==='authorization'&&c.passed&&!authorized)return '限定授權證據未同步或範圍不符，暫不顯示正式分數。';
      if(c.id!=='current_forecast')return c.detail||'';
      if(current)return '資料日 '+row.date+'｜目標交易日 '+row.next_session+'｜實際留存 '+localTime(row.created_at_utc)+
        '｜有效至 '+localTime(proof.valid_until_taipei)+'（台北）｜'+row.valid_factors+'/6 因子；本項僅核對預測資料，授權另列。';
      return c.passed?'上次預測已到期或新版證據未同步；等待本次有效 V2 預測。':
        [c.forecast_session?'資料日 '+c.forecast_session:'',c.next_session?'目標交易日 '+c.next_session:'',c.detail].filter(Boolean).join('｜');
    };
    el('gate-checks').innerHTML='<ul>'+ (gate?.checks||[]).map(c=>{
      const pass=c.id==='current_forecast'?current:c.id==='authorization'?authorized:c.passed===true, detail=gateDetails(c);
      return '<li class="'+(pass?'':'warn')+'" data-check-id="'+esc(c.id)+'">'+esc(c.label)+'：'+(pass?'通過':c.id==='current_forecast'&&c.passed?'待更新':'待完成')+
        (detail?'<div class="small muted">'+esc(detail)+'</div>':'')+'</li>';
    }).join('')+'</ul><a href="model_readiness.json">查看品質關卡報告</a>'+
      (authorized?' · <a href="production_model_authorization.json">正式評分限定授權與證據</a>':'');

    el('risk-count').textContent=data.historical_sessions+' 個交易日已整合 · '+data.valid_historical_scores+' 筆歷史研究分數';
    el('risk-limitations').innerHTML=data.limitations.map(s=>'<li>'+esc(s)+'</li>').join('');
    el('risk-error').textContent='';renderHistory();
    }catch(e){
      clearScores();
      integrity(['評分檔無法核對。']);
      el('risk-error').textContent=e.message+'，約一分鐘後重試。';
    }finally{
      loading=false;
    }
  }
  el('risk-series').onchange=renderHistory;el('risk-range').onchange=renderHistory;
  async function forwardHealth(){const block=el('forward-health'),details=el('warmstart-progress');try{
    const h=await getRadarData('warmstart_forward_status.json');
    if(h?.version!=='warmstart_v2'||!Number.isFinite(Date.parse(h.checked_at_utc))||h.research_use_requires_forward_validation!==false||
        h.independent_validation_passed!==false||h.production_scoring_authorized!==false)throw Error('新版驗證報告格式錯誤');
    if(h.status==='audit_failed')throw Error('新版證據稽核未通過，研究版其他資料仍可使用');
    const hs=['5d','20d'];
    if(![h.predictions,h.outcomes,h.daily_market_records,h.preopen_daily_market_records,h.recovered_daily_market_records].every(n=>Number.isInteger(n)&&n>=0)||
        !hs.every(k=>Number.isInteger(h.horizons?.[k]?.nonoverlapping?.samples)&&h.horizons[k].all_overlapping.samples>=h.horizons[k].nonoverlapping.samples&&h.horizons[k].minimum_nonoverlapping===30)){
      throw Error('成熟樣本統計格式錯誤');
    }
    const last=new Date(h.checked_at_utc);
    const loc=value=>new Intl.DateTimeFormat('zh-TW',{timeZone:'Asia/Taipei',dateStyle:'short',timeStyle:'short'}).format(new Date(value));
    const stale=Date.now()-last.getTime()>30*3600000||
        (h.inside_capture_window&&Date.now()>=Date.parse(h.capture_deadline_taipei)&&h.status!=='captured');
    const labels={captured:'預測已留存',waiting_for_valid_inputs:'資料待齊，將重試',outside_capture_window:'非事前預測時段'};
    block.textContent=(stale?'上次留存，待下一次排程核對｜':'')+'資料日 '+h.anchor_session+'｜'+(labels[h.status]||h.status)+'｜暖機 '+(h.warmup_complete?'已完成':'尚未完成')+'｜實際檢查 '+loc(h.checked_at_utc)+'（台北）';
    block.classList.toggle('warn',stale||h.status!=='captured'||!h.daily_market_record_present);
    const items=[
      '每日市場資料：'+h.daily_market_records+' 筆（盤前留存 '+h.preopen_daily_market_records+'、歷史補齊 '+h.recovered_daily_market_records+'）；最新資料日 '+(h.daily_market_record_present?'已齊':'待補'),
      '實際前瞻預測：'+h.predictions+' 筆；成熟結果 '+h.outcomes+' 筆（兩期間合計）',
      h.latest_prediction_created_at_utc?'最近預測：'+h.latest_prediction_session+' 資料，'+loc(h.latest_prediction_created_at_utc)+' 實際留存':'尚無實際事前預測',
      ...hs.map(k=>{const v=h.horizons[k];return k.replace('d',' 日')+'成熟樣本：'+v.nonoverlapping.samples+'／30 筆（互不重疊）；全部成熟 '+v.all_overlapping.samples+'、待成熟 '+v.pending+(v.first_possible_maturity_session?'，下次最早成熟 '+v.first_possible_maturity_session:'');}),
      '研究版使用：不需等待成熟樣本。正式可靠性檢驗：尚未通過獨立驗證。',
      ...(h.missed_sessions_after_first_prediction?.length?['未留存預測日期（不補發）：'+h.missed_sessions_after_first_prediction.join('、')]:[]),
      ...Object.entries(h.errors||{}).map(([k,v])=>'資料待核對 '+k+'：'+v)
    ];
    details.replaceChildren(...items.map((value,i)=>{const p=document.createElement('p');p.className='small '+(value.startsWith('資料待核對')||value.startsWith('未留存')?'warn':'muted');p.textContent=value;return p;}));
  }catch(e){block.textContent='無法確認新版前瞻蒐集狀態：'+(e.message||'報告無法讀取')+'。不代表零樣本或低風險。';block.classList.add('warn');details.replaceChildren();}}
  load();forwardHealth();setInterval(()=>{load();forwardHealth();},60000);
})();
