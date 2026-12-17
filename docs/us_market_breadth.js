/* Dated US participation; separate supplementary SOX/NDX from actual breadth. */
window.renderUSMarketBreadth = function(snapshot,quality) {
  const root=document.getElementById('us-breadth-content');
  if(!root)return;
  const m=snapshot?.metrics?.breadth;
  const record=m?.market_breadth;
  const q=quality?.metrics?.breadth;
  const fmt=n=>Number.isFinite(n)?n.toLocaleString('zh-TW',{minimumFractionDigits:2,maximumFractionDigits:2}):'—';
  const item=(tag,text,cls)=>{
    const e=document.createElement(tag);
    e.textContent=text??'';
    if(cls)e.className=cls;
    return e;
  };
  const matches=record?.version==='sp500_breadth_v1'&&m?.breadth_measure==='sp500_above_sma50'&&
    m?.date===record.date&&m?.value===record.ma50?.pct&&
    [20,50,200].every(w=>{
      const v=record?.['ma'+w];
      return Number.isInteger(v?.above)&&Number.isInteger(v?.total)&&v.total>0&&v.above>=0&&
        v.above<=v.total&&Number.isFinite(v?.pct)&&Math.abs(100*v.above/v.total-v.pct)<=.00501;
    });
  if(!matches){
    root.dataset.status='unavailable';
    root.replaceChildren(item('p','美股市場廣度待取得合格收盤資料；市場廣度 10% 暫不計分。','warn'));
    return;
  }
  const ok=quality?.snapshot_updated_at===snapshot?.updated_utc&&q?.quality==='pass'&&q.date===record.date&&
    m.status==='ok'&&m.cache_status!=='stale'&&!m.last_error&&m.expected_us_session===record.date;
  root.dataset.status=ok?'qualified':'withheld';
  const reading=(key,value,suffix='%')=>{
    const node=item('span',fmt(value)+suffix);
    node.dataset.riskNumber=key;
    node.dataset.riskDate=record.date;
    return node;
  };
  const heading=item('p','資料日（美東） '+record.date+'｜'+(ok?'通過資料品質；納入全球評分 10%':'上次已留存；本輪不納入評分')+
    '｜應取得 '+(m.expected_us_session||'待確認'),ok?'small muted':'warn');
  const grid=item('div','','grid');
  for(const w of [20,50,200]){
    const value=record['ma'+w];
    const card=item('div','','card');
    card.append(item('div','站上 '+w+' 日均線'+(w===50?'｜全球評分因子':'｜輔助觀察'),'muted small'));
    const v=item('div','','v');
    v.append(reading(w===50?'breadth-value':'breadth-ma'+w,value.pct));
    const track=item('div','','us-breadth-track');
    const bar=item('div','','us-breadth-fill');
    bar.style.width=Math.max(0,Math.min(100,value.pct))+'%';
    if(ok&&value.pct<=(w===200?40:30))bar.classList.add('us-breadth-alert');
    track.append(bar);
    track.setAttribute('role','img');
    track.setAttribute('aria-label','站上均線比例 '+fmt(value.pct)+'%');
    card.append(v,track,item('p',value.above+'／'+value.total+' 檔（來源有效收盤分母）','small muted'));
    grid.append(card);
  }
  const context=item('p','當日上漲 '+record.advance_decline.advances+' 檔、下跌 '+record.advance_decline.declines+
    ' 檔、平盤 '+record.advance_decline.unchanged+' 檔。');
  if(Number.isFinite(record.ma50_change_5d_pp)){
    context.append(document.createTextNode(' 50 日線參與率近 5 個交易日變動 '),
      reading('breadth-change5',record.ma50_change_5d_pp,' 個百分點'),document.createTextNode('。'));
  }
  const score=item('p',ok?'廣度強度 = 100 − 50 日線參與率 = '+fmt(record.risk_signal)+'／100；全球原始權重 10%。':
    '最新美股收盤資料未完成一致性核對，就不將上次數字當成本輪有效分數。','small muted');
  const ratio=m.sox_ndx;
  const ratioNote=item('p',Number.isFinite(ratio?.value)?
    '費半／Nasdaq 100 相對強弱 '+ratio.value.toFixed(4)+'（'+(ratio.date||'日期待確認')+'）'+
      (ratio.status!=='ok'?' · 上次快照':'')+'；此比值僅供觀察，不計入市場廣度權重。':
    '費半／Nasdaq 100 相對強弱待取得；不影響廣度的統計口徑。','small muted');
  const limit=item('p','涵蓋 S&P 500 成分證券，非全美上市股票。採 DeanFi 的 Yahoo Finance 調整收盤價統計，兩個同源報表核對，非交易所逐筆認證；個別證券完整均線樣本未獨立驗證。','small muted');
  root.replaceChildren(heading,grid,context,score,ratioNote,limit);
};
