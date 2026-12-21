import csv,io,json,urllib.request,urllib.parse,datetime,pathlib,os,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from threading import Lock
from collect_taifex_three_year import extract as extract_tx
import taiwan_crash_watch as crash_watch
import taiwan_credit
import taiwan_market_breadth
import premarket_capture
import us_market_breadth
import taiwan_freshness as freshness
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/"docs"/"data.json"
NOW=datetime.datetime.now(datetime.timezone.utc)
CATALOG=[
("hy","美國高收益債利差","信用","FRED","daily"),("ig","美國投資等級債利差","信用","FRED","daily"),("vix","VIX","信用","FRED","daily"),("us10y","美國10年期公債殖利率","信用","FRED","daily"),("nfci","芝加哥金融情勢指數","信用","FRED","weekly"),
("indices","S&P 500 / Nasdaq 100","美股","Yahoo Finance 非官方","daily"),("breadth","美股市場廣度｜S&P 500 站上50日線","美股","DeanFi / Yahoo Finance 非官方","daily"),("prime","高盛 Prime Book AI 資金流","美股","高盛授權報告","weekly"),("supply","美股回購與IPO供給","美股","SEC/交易所","monthly"),
("capex","AI 巨頭資本支出指引","AI","公司季報","quarterly"),("fcf","AI 巨頭自由現金流","AI","公司季報","quarterly"),("eps","Nasdaq 100 EPS 預估修正","AI","需授權一致預估","weekly"),("airev","AI晶片與雲端營收","AI","公司財報","quarterly"),
("margin","台股融資餘額","台股","TWSE/TPEx","daily"),("maint","全市場整戶擔保維持率","台股","TWSE 臺股儀表板","daily"),("inst","三大法人及期貨部位","台股","TWSE/TAIFEX","daily"),("taiex","台股回撤與成交量","台股","TWSE","daily"),("fx","美元兌新台幣與美元指數","匯率","Yahoo Finance 非官方","daily")]
FRED={"hy":"BAMLH0A0HYM2","ig":"BAMLC0A0CM","vix":"VIXCLS","us10y":"DGS10","nfci":"NFCI"}
YAHOO={"ndx":"%5ENDX","spx":"%5EGSPC","tw":"%5ETWII","twd":"TWD%3DX","sox":"%5ESOX","dxy":"DX-Y.NYB"}
US_CLOSE_KEYS={"ndx","spx","sox"}
# The existing collector and the supplemental Taiwan monitor use separate
# request budgets. The monitor fetches issuer quote batches only in trading hours.
MAX_REQUESTS=int(os.getenv("MAX_REQUESTS_PER_RUN","25"))
MAX_RETRIES=0
def request_stats():
 return {"requests":0,"success":0,"failure":0,"by_host":{},"errors":[],"skipped":[]}
STATS=request_stats()
WATCH_MAX_REQUESTS=24
STATS_LOCK=Lock()
def fetch(url,timeout=9,*,stats=STATS,limit=MAX_REQUESTS):
 host=urllib.parse.urlparse(url).hostname or "unknown"
 last=None
 for attempt in range(MAX_RETRIES+1):
  with STATS_LOCK:
   if stats["requests"]>=limit:raise RuntimeError("request_budget_exceeded")
   stats["requests"]+=1
   stats["by_host"][host]=stats["by_host"].get(host,0)+1
  try:
   req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0","Accept":"application/json,text/csv,*/*"})
   with urllib.request.urlopen(req,timeout=timeout) as r:body=r.read().decode("utf-8-sig")
   with STATS_LOCK:
    stats["success"]+=1
   return body
  except Exception as exc:
   with STATS_LOCK:
    stats["failure"]+=1
    stats["errors"].append(host+":"+type(exc).__name__)
   last=exc
   if attempt<MAX_RETRIES:time.sleep(0.5)
 raise last
def due(old,key,hours):
 oldmetric=old.get("metrics",{}).get(key,{})
 stamp=oldmetric.get("checked_at")
 if not stamp:return True
 try:return (NOW-datetime.datetime.fromisoformat(stamp)).total_seconds()>=hours*3600
 except (TypeError,ValueError):return True
def cached(metrics,old,key):
 oldmetric=old.get("metrics",{}).get(key)
 if oldmetric and oldmetric.get("status") in ("ok","partial"):
  metrics[key]=dict(oldmetric)
  metrics[key]["cache_status"]="cached"
  return True
 return False
def fred(series):
 since=(NOW-datetime.timedelta(days=130)).date().isoformat()
 key=os.getenv("FRED_API_KEY","").strip()
 if not key:raise RuntimeError("FRED_API_KEY_missing")
 params=urllib.parse.urlencode({"series_id":series,"api_key":key,"file_type":"json","observation_start":since})
 url="https://api.stlouisfed.org/fred/series/observations?"+params
 # Never log the full request URL: it contains the private API key.
 raw=fetch(url,timeout=12)
 obj=json.loads(raw)
 if "error_code" in obj:raise RuntimeError("FRED_API_error_"+str(obj["error_code"]))
 rows=[]
 for item in obj.get("observations",[]):
  try:rows.append((item["date"],float(item["value"])))
  except (ValueError,TypeError,KeyError):pass
 if not rows:raise ValueError("FRED_empty_observations")
 return rows,"FRED official API"
def yahoo(symbol, *, completed_through=None):
 raw=json.loads(fetch("https://query1.finance.yahoo.com/v8/finance/chart/"+symbol+"?range=1y&interval=1d"))
 if completed_through:
  closes=crash_watch.us_prices(raw,urllib.parse.unquote(symbol))
  return [(session,value) for session,value in sorted(closes.items())
          if value is not None and session<=completed_through]
 j=raw["chart"]["result"][0]
 return [(datetime.datetime.fromtimestamp(t,datetime.timezone.utc).strftime("%Y-%m-%d"),float(v)) for t,v in zip(j["timestamp"],j["indicators"]["quote"][0]["close"]) if v is not None]
def entry(rows,url,unit=""):
 if not rows:raise ValueError("empty source")
 return {"status":"ok","value":round(rows[-1][1],3),"date":rows[-1][0],"unit":unit,"source_url":url,"history":[{"date":d,"value":round(v,3)} for d,v in rows[-90:]]}
def telegram(msg):
 token=os.getenv("TELEGRAM_BOT_TOKEN");chat=os.getenv("TELEGRAM_CHAT_ID")
 if not token or not chat:return False
 data=urllib.parse.urlencode({"chat_id":chat,"text":msg}).encode()
 req=urllib.request.Request("https://api.telegram.org/bot"+token+"/sendMessage",data=data,method="POST")
 with urllib.request.urlopen(req,timeout=12) as r:return r.status==200

# Taiwan official public-data endpoints; field mappings are validated before publishing values.
TW_ENDPOINTS={
 "margin":"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?selectType=ALL&response=json",
 "cash_inst":"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json",
 "futures":"https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate",
}
def num(value):
 if value is None:return None
 try:return float(str(value).replace(",","").replace("%","").strip())
 except (ValueError,TypeError):return None
def pick(row,*names):
 for name in names:
  if name in row and row[name] not in (None,"","--","-"):return row[name]
 return None
def date_of(row):
 raw=str(pick(row,"Date","date","日期","交易日期","日期(交易日)") or "")
 if raw.isdigit() and len(raw)==7:return f"{int(raw[:3])+1911:04d}-{raw[3:5]}-{raw[5:7]}"
 if len(raw)==8 and raw.isdigit():return raw[:4]+"-"+raw[4:6]+"-"+raw[6:]
 if "/" in raw:
  p=raw.split("/")
  if len(p)==3 and all(v.isdigit() for v in p):
   year=int(p[0]);return f"{year+1911 if year<1911 else year:04d}-{int(p[1]):02d}-{int(p[2]):02d}"
 return raw[:10] if len(raw)>=10 else ""
def official_rows(url):
 obj=json.loads(fetch(url,timeout=12))
 if isinstance(obj,list):return obj
 if isinstance(obj,dict):
  for field in ("data","Data","records"):
   if isinstance(obj.get(field),list):
    rows=obj[field]
    if obj.get("fields") and all(isinstance(x,list) for x in rows):return [dict(zip(obj["fields"],x)) for x in rows]
    if all(isinstance(x,list) and len(x)==4 for x in rows):return [dict(zip(("單位名稱","買進金額","賣出金額","買賣差額"),x)) for x in rows]
    if all(isinstance(x,list) for x in rows):return [dict(zip(("項目","買進","賣出","現金(券)償還","前日餘額","今日餘額"),x)) for x in rows]
    return rows
 raise ValueError("unexpected_official_schema")
def official_daily_taiwan(day):
 url="https://www.taifex.com.tw/cht/3/futContractsDateExcel?"+urllib.parse.urlencode(
  {"queryDate":day.replace("-","/"),"commodityId":"TXF","queryType":"1"})
 report=extract_tx(fetch(url,timeout=12).encode("utf-8"),day,url)
 return {"status":"ok","source_url":url,"provider":"TAIFEX","date":day,"unit":"口",
         "foreign_tx_net_oi":report["value"],"contract":"臺股期貨","trader":"外資及陸資"}

def expected_taifex_session(now):
 return freshness.expected_session(now,crash_watch.calendar(),freshness.CUTOFFS["futures"])

def current_taifex_record(record,expected,today):
 date=record.get("date")
 return (crash_watch.available(record) and record.get("provider")=="TAIFEX"
         and record.get("unit")=="口" and type(record.get("foreign_tx_net_oi")) is int
         and isinstance(date,str) and expected<=date<=today)

def taiwan(metrics,old,*,allowed=None,expected_dates=None,days=None):
 previous=old.get("metrics",{})
 checks=old.setdefault("source_checks",{})
 local=NOW.astimezone(datetime.timezone(datetime.timedelta(hours=8)))
 day=local.date().isoformat()
 days=crash_watch.calendar() if days is None else days
 expected_dates=freshness.expected_dates(NOW,days) if expected_dates is None else expected_dates
 expected_futures=expected_dates["futures"]
 for kind,url in TW_ENDPOINTS.items():
  key="margin" if kind=="margin" else "inst"
  prev=previous.get(key,{})
  prev_record=prev.get("official_sources",{}).get(kind,{})
  expected=expected_dates[kind]
  fresh=freshness.current(prev_record,expected,NOW,days)
  if kind=="futures" and expected:
   fresh=fresh and current_taifex_record(prev_record,expected,day)
  record=dict(prev_record)
  if fresh:
   record["cache_status"]="cached"
  permitted=expected is not None and (allowed is None or kind in allowed)
  if not fresh and permitted and kind!="futures":
   try:
    raw_date=None
    if kind in ("cash_inst","margin"):
     query=url+"&date="+expected.replace("-","")
     obj=json.loads(fetch(query,timeout=12))
     if not isinstance(obj,dict):raise ValueError("unexpected_summary_schema")
     raw_date=obj.get("date")
     if kind=="margin":
      tables=obj.get("tables")
      if not isinstance(tables,list):raise ValueError("margin_missing_tables")
      summary_tables=[t for t in tables if isinstance(t,dict) and isinstance(t.get("data"),list) and isinstance(t.get("fields"),list) and any("融資金額" in str(row[0]) for row in t["data"] if isinstance(row,list) and row)]
      if len(summary_tables)!=1:raise ValueError("margin_summary_table_not_unique")
      t=summary_tables[0]
      fields=t["fields"]
      if "今日餘額" not in fields:raise ValueError("margin_today_balance_missing")
      rows=[dict(zip(fields,row)) for row in t["data"] if isinstance(row,list) and len(row)==len(fields)]
     else:
      data=obj.get("data")
      fields=obj.get("fields")
      if not isinstance(data,list):raise ValueError("cash_missing_data")
      rows=[dict(zip(fields or ("單位名稱","買進金額","賣出金額","買賣差額"),r)) for r in data if isinstance(r,list)]
    else:rows=official_rows(url)
    if not rows or not isinstance(rows[0],dict):raise ValueError("unexpected_rows")
    record={"checked_at":NOW.isoformat(),"source_url":url,"records":len(rows),"sample_fields":list(rows[0])[:25]}
    if raw_date:
     normalized=date_of({"Date":str(raw_date)})
     if normalized:record["date"]=normalized
    if kind=="margin":
     summary=[r for r in rows if "融資金額" in str(pick(r,"項目","Item") or "")]
     if len(summary)!=1:raise ValueError("margin_amount_row_not_unique")
     if len(summary)==1:
      r=summary[0]
      thousands=num(pick(r,"今日餘額","TodayBalance","Balance"))
      if thousands is None or thousands<=0:raise ValueError("margin_invalid_amount")
      if thousands is not None and thousands>=0:
       record.update(status="ok",value=round(thousands*1000),unit="TWD",provider="TWSE",scope="TWSE上市市場",reason="證交所信用交易統計：融資金額（仟元）今日餘額；次日可能調帳",source_unit="仟元",amount_thousands=round(thousands))
    elif kind=="cash_inst":
     categories=[]
     for r in rows:
      name=pick(r,"單位名稱","名稱","Name")
      net=num(pick(r,"買賣差額","買賣超金額","買賣超","Difference"))
      if name is not None and net is not None:categories.append({"name":name,"net_twd":round(net)})
     if len(categories)>=5 and any("合計" in x["name"] for x in categories):
      record.update(status="ok",categories=categories,unit="TWD",provider="TWSE",reason="集中市場法人現貨買賣超金額；外資自營商不重複計入合計")
    elif kind=="futures":
     candidates=[r for r in rows if str(pick(r,"ContractCode","商品名稱","契約") or "").strip() in ("臺股期貨","台股期貨","TX") and "外資" in str(pick(r,"Item","身份別","交易人類別") or "")]
     if len(candidates)==1:
      r=candidates[0];net=num(pick(r,"OpenInterest(Net)","未平倉口數(淨額)","未平倉淨額"))
      if net is not None and date_of(r):
       record.update(status="ok",foreign_tx_net_oi=round(net),date=date_of(r),unit="口",provider="TAIFEX",contract=str(pick(r,"ContractCode","商品名稱","契約")),trader=str(pick(r,"Item","身份別","交易人類別")))
    if not freshness.current(record,expected,NOW,days):raise ValueError("expected_TWSE_session_missing")
    if record.get("status") in ("ok","partial"):checks["tw_"+kind]=NOW.isoformat()
    else:record["status"]="unavailable";record["reason"]="schema_validation_failed"
    print("Taiwan",kind,record["status"],record.get("date",""),flush=True)
   except Exception as exc:
    record=dict(prev_record) if prev_record.get("status") in ("ok","partial") else {"status":"unavailable","source_url":url}
    record["cache_status"]="stale" if record.get("status") in ("ok","partial") else "unavailable"
    record["last_error"]=type(exc).__name__+": "+str(exc)[:120]
    print("Taiwan",kind,"fallback",type(exc).__name__,flush=True)
  if not record and prev_record:record=dict(prev_record)
  if kind=="futures" and permitted and expected_futures and not fresh:
   # Never replace an already verified current-session record with the
   # lagging open API or an unsuccessful recheck. Otherwise fetch exactly
   # the most recent due session, not the current calendar date.
   if current_taifex_record(prev_record,expected_futures,day):
    record=dict(prev_record,cache_status="cached")
    print("Taiwan",kind,"preserved verified session",record["date"],flush=True)
   else:
    try:
     same_day=official_daily_taiwan(expected_futures)
     if not current_taifex_record(same_day,expected_futures,day):
      raise ValueError("dated_TAIFEX_session_not_verified")
     record=dict(same_day,checked_at=NOW.isoformat())
     checks["tw_"+kind]=NOW.isoformat()
     print("Taiwan",kind,"verified dated endpoint",expected_futures,flush=True)
    except Exception as exc:
     if record.get("status") in ("ok","partial"):
      record.update(cache_status="stale",last_error="expected_TAIFEX_session_missing: "+type(exc).__name__)
     print("Taiwan",kind,"dated endpoint unavailable",expected_futures,type(exc).__name__,flush=True)
  if not freshness.current(record,expected,NOW,days):
   record=dict(record,cache_status="stale",expected_date=expected)
   record.setdefault("last_error","expected_session_missing_or_unverified")
  elif record:
   record["expected_date"]=expected
  if record:metrics[key].setdefault("official_sources",{})[kind]=record
  if kind=="margin" and record.get("status")=="ok" and record.get("unit")=="TWD":
   for field in ("cache_status","last_error"):metrics["margin"].pop(field,None)
   metrics["margin"].update({k:v for k,v in record.items() if k not in ("sample_fields","records")})
  elif kind=="cash_inst" and record.get("status")=="ok":
   metrics["inst"]["cash_categories"]=record["categories"]
   metrics["inst"]["cash_date"]=record.get("date")
  elif kind=="futures" and record.get("status")=="ok":
   metrics["inst"]["foreign_tx_net_oi"]=record["foreign_tx_net_oi"]
   metrics["inst"]["futures_date"]=record.get("date")
   metrics["inst"]["futures_contract"]=record.get("contract")
 if metrics["inst"].get("cash_categories") or metrics["inst"].get("foreign_tx_net_oi") is not None:
  metrics["inst"]["status"]="partial"
  metrics["inst"]["reason"]="法人現貨金額與期貨口數分別顯示"
  metrics["inst"]["date"]=metrics["inst"].get("futures_date") or metrics["inst"].get("cash_date")
 if metrics["margin"]["status"]=="unavailable" and previous.get("margin",{}).get("status") in ("ok","partial"):
  for field,value in previous["margin"].items():
   if field not in ("name","group","source","frequency"):metrics["margin"][field]=value
  metrics["margin"]["cache_status"]="stale"

def update_credit(metrics,old,fetch,expected,allowed,days):
 prior=old.get("taiwan_crash_watch",{}).get("credit",{})
 if "maint" in allowed:
  return taiwan_credit.refresh(metrics["maint"],fetch,expected["maint"],days,count=1)
 retained=old.get("metrics",{}).get("maint",{})
 if retained:metrics["maint"]=dict(retained)
 if not freshness.current(metrics["maint"],expected["maint"],NOW,days):
  metrics["maint"].update(cache_status="stale",expected_date=expected["maint"])
  return dict(prior,status="pending",expected_date=expected["maint"])
 return dict(prior,expected_date=expected["maint"],status="ok")

def postclose_only(old,days,expected,allowed,ledger):
 # The extra schedules never collect US markets or replay live quote feeds.
 # Use existing verified snapshot and update only the missing Taiwan sources.
 import copy
 payload=copy.deepcopy(old)
 metrics=payload["metrics"]
 taiwan(metrics,old,allowed=allowed,expected_dates=expected,days=days)
 watch=payload.setdefault("taiwan_crash_watch",{})
 watch["credit"]=update_credit(metrics,old,fetch,expected,allowed,days)
 if allowed and set(allowed)&{"margin","cash_inst"}:
  sessions=crash_watch.sessions_through(datetime.date.fromisoformat(expected["margin"]),6,days)
  if sessions:watch["leverage"]=crash_watch.leverage(metrics,sessions,fetch,watch.get("leverage",{}))
 payload.update(updated_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                source_checks=old.get("source_checks",{}),request_stats=STATS,
                postclose_status=freshness.report(metrics,ledger,NOW,days))
 OUT.write_text(json.dumps(payload,ensure_ascii=False,indent=2))
 print("Post-close targeted:",allowed,"requests",STATS["requests"],payload["postclose_status"],flush=True)

def main():
 try:old=json.loads(OUT.read_text())
 except (FileNotFoundError,ValueError):old={}
 days=crash_watch.calendar()
 reserved=os.getenv("RADAR_POSTCLOSE_PLAN")
 if reserved:
  plan=json.loads(pathlib.Path(reserved).read_text())
  NOW_reserved=datetime.datetime.fromisoformat(plan["planned_at"])
  expected,allowed,ledger=plan["expected"],plan["allowed"],plan["ledger"]
  # The reservation is made immediately before this collector, after all
  # pre-market/forward work. Never reuse an old execution's request budget.
  if abs((NOW-NOW_reserved).total_seconds())>300:raise RuntimeError("postclose_reservation_expired")
 else:
  expected,allowed,ledger=freshness.plan(old.get("metrics",{}),old.get("postclose_status",{}),NOW,days)
 if os.getenv("RADAR_POSTCLOSE_ONLY")=="1" and old.get("metrics"):
  postclose_only(old,days,expected,allowed,ledger)
  return
 previous=old.get("active_alerts",{})
 previous_failures=old.get("source_failure_streaks",{})
 metrics={k:{"name":n,"group":g,"source":s,"frequency":f,"status":"unavailable","reason":"尚未接入可靠來源"} for k,n,g,s,f in CATALOG}
 def fetch_one_fred(item):
  k,series=item
  rows,provider=fred(series)
  e=entry(rows,"https://fred.stlouisfed.org/series/"+series,"index" if k in ("nfci","vix") else "%")
  e["provider"]=provider
  e["checked_at"]=NOW.isoformat()
  if provider.startswith("DBnomics"):e["mirror_url"]="https://db.nomics.world/FRED/"+series
  if k=="hy" and len(rows)>20:e["change20bp"]=round((rows[-1][1]-rows[-21][1])*100,1)
  return k,e
 with ThreadPoolExecutor(max_workers=5) as pool:
  futures={pool.submit(fetch_one_fred,item):item[0] for item in FRED.items() if (old.get("metrics",{}).get(item[0],{}).get("provider")!="FRED official API" or due(old,item[0],24))}
  for k in FRED:
   if old.get("metrics",{}).get(k,{}).get("provider")=="FRED official API" and not due(old,k,24):
    if not cached(metrics,old,k):
     metrics[k].update({field:value for field,value in old.get("metrics",{}).get(k,{}).items() if field not in ("name","group","source","frequency")})
  for future in as_completed(futures):
   k=futures[future]
   try:
    _,e=future.result()
    metrics[k].update(e)
    print("FRED",k,e["provider"],e["date"],e["value"],flush=True)
   except Exception as exc:
    if not cached(metrics,old,k):metrics[k]["reason"]="來源錯誤："+str(exc)[:150]
    metrics[k]["last_error"]=str(exc)[:150]
    metrics[k]["checked_at"]=NOW.isoformat()
    print("FRED",k,"unavailable",str(exc)[:150],flush=True)
 taiwan(metrics,old,allowed=allowed,expected_dates=expected,days=days)
 prices={}
 completed_us=crash_watch.expected_us_session(NOW)
 for k,s in YAHOO.items():
  if k in US_CLOSE_KEYS and not completed_us:continue
  try:
   rows=yahoo(s,completed_through=completed_us if k in US_CLOSE_KEYS else None)
   if rows:prices[k]=rows
  except Exception:pass
 if "ndx" in prices:
  a=prices["ndx"];high=max(v for _,v in a);e=entry(a,"https://finance.yahoo.com/quote/%5ENDX/","points")
  e["drawdown_pct"]=round(100*(high-a[-1][1])/high,2);e["reference"]="近一年最高收盤價"
  if "spx" in prices and prices["spx"][-1][0]==a[-1][0]:e["spx"]=round(prices["spx"][-1][1],2)
  e["checked_at"]=NOW.isoformat()
  metrics["indices"].update(e)
 # Keep vendor quotes as a same-day comparison only. TWSE owns the display close.
 days=crash_watch.calendar()
 closes=crash_watch.publish_official_close(
  metrics["taiex"],old.get("metrics",{}).get("taiex",{}),fetch,NOW,days)
 official_date=metrics["taiex"].get("date")
 comparable_close=next((v for d,v in prices.get("tw",[]) if d==official_date),None)
 if comparable_close is not None:
  metrics["taiex"]["yahoo_comparison"]={"date":official_date,"value":comparable_close,"status":"ok"}
 if "twd" in prices:
  metrics["fx"].update(entry(prices["twd"],"https://finance.yahoo.com/quote/TWD=X/","TWD per USD"))
  metrics["fx"]["checked_at"]=NOW.isoformat()
  if "dxy" in prices:metrics["fx"]["dxy"]=round(prices["dxy"][-1][1],2)
 # Actual market breadth is a separately quality-gated S&P 500 share of
 # members above SMA50. The previous SOX/NDX ratio remains supplementary.
 # Two bounded requests only when the expected US session is not retained.
 metrics["breadth"].update(us_market_breadth.refresh(ROOT))
 if "sox" in prices and "ndx" in prices and prices["sox"][-1][0]==prices["ndx"][-1][0]:
  metrics["breadth"]["sox_ndx"]={"status":"ok","value":round(prices["sox"][-1][1]/prices["ndx"][-1][1],4),
      "date":prices["sox"][-1][0],"unit":"SOX/NDX","source_url":"https://finance.yahoo.com/quote/%5ESOX/"}
 else:
  previous_breadth=old.get("metrics",{}).get("breadth",{})
  ratio=previous_breadth.get("sox_ndx")
  if not ratio and previous_breadth.get("unit")=="SOX/NDX":
   ratio={k:previous_breadth.get(k) for k in ("value","date","unit","source_url")}
  if ratio and ratio.get("value") is not None:
   metrics["breadth"]["sox_ndx"]=dict(ratio,status="unavailable",cache_status="stale")
 for key in ("indices","fx"):
  if metrics[key]["status"]=="unavailable" and cached(metrics,old,key):metrics[key]["cache_status"]="stale"
 alerts={}
 for prefix,k in [("hy","hy"),("vix","vix"),("ndx","indices"),("tw","taiex")]:
  if metrics[k]["status"]!="ok" or metrics[k].get("cache_status")=="stale" or metrics[k].get("last_error") or (k=="taiex" and "drawdown_pct" not in metrics[k]):alerts.update({key:v for key,v in previous.items() if key.startswith(prefix)})
 def rule(key,trigger,severity,message):
  if trigger:alerts[key]={"severity":severity,"message":message,"first_seen":previous.get(key,{}).get("first_seen",NOW.isoformat())}
 h=metrics["hy"];v=metrics["vix"];n=metrics["indices"];t=metrics["taiex"]
 if h["status"]=="ok" and not h.get("last_error") and h.get("cache_status")!="stale":
  rule("hy4",h["value"]>=4,"warning","HY OAS ≥4%："+str(h["value"])+"%")
  if "change20bp" in h:rule("hy75",h["change20bp"]>=75,"warning","HY OAS 20交易日擴大 ≥75bp："+str(h["change20bp"])+"bp")
 if v["status"]=="ok" and not v.get("last_error") and v.get("cache_status")!="stale":
  for threshold in (25,35):rule("vix"+str(threshold),v["value"]>=threshold,"critical" if threshold==35 else "warning","VIX ≥"+str(threshold)+"："+str(v["value"]))
 if n["status"]=="ok" and n.get("cache_status")!="stale":
  for threshold in (10,20):rule("ndx"+str(threshold),n["drawdown_pct"]>=threshold,"critical" if threshold==20 else "warning","Nasdaq 100 近一年高點回撤 ≥"+str(threshold)+"%："+str(n["drawdown_pct"])+"%")
 if t["status"]=="ok" and t.get("cache_status")!="stale" and "drawdown_pct" in t:
  for threshold in (5,10,15,20,25):rule("tw"+str(threshold),t["drawdown_pct"]>=threshold,"critical" if threshold>=20 else "warning","台股近一年高點回撤 ≥"+str(threshold)+"%："+str(t["drawdown_pct"])+"%")
 pending=old.get("pending_notifications",[])
 for key,a in alerts.items():
  if key not in previous and not any(x["key"]==key for x in pending):pending.append({"key":key,"message":a["message"]})
 # Monitor source health without repeatedly creating the same incident.
 streaks={}
 for key in list(FRED)+["indices","taiex","fx"]:
  m=metrics[key]
  failed=(m["status"]=="unavailable" or m.get("cache_status")=="stale" or bool(m.get("last_error")))
  streaks[key]=(previous_failures.get(key,0)+1) if failed else 0
  if streaks[key]>=3 and previous_failures.get(key,0)<3:
   pending.append({"key":"health_"+key,"message":"資料來源連續失敗3次："+key})
 if STATS["requests"]>=MAX_REQUESTS and old.get("request_stats",{}).get("requests",0)<MAX_REQUESTS:
  pending.append({"key":"health_budget","message":"API請求達單次上限："+str(MAX_REQUESTS)})
 if pending:
  try:
   if telegram("全球金融風險雷達\n"+"\n".join("• "+p["message"] for p in pending)+"\n詳情請查看儀表板"):pending=[]
  except Exception as exc:print("Telegram delivery failed:",type(exc).__name__)
 watch_stats=request_stats()
 def fetch_watch(source):
  return fetch(source,stats=watch_stats,limit=WATCH_MAX_REQUESTS)
 previous_watch=old.get("taiwan_crash_watch",{})
 try:
  premarket_record=premarket_capture.latest_record(ROOT,days,datetime.datetime.now(datetime.timezone.utc))
 except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
  print("Premarket ledger withheld:",type(exc).__name__,str(exc)[:150],flush=True)
  premarket_record=None
  if previous_watch.get("premarket",{}).get("capture_version")==premarket_capture.VERSION:
   previous_watch={k:v for k,v in previous_watch.items() if k!="premarket"}
 watch=crash_watch.snapshot(metrics,previous_watch,closes,fetch_watch,
                            datetime.datetime.now(datetime.timezone.utc),days,
                            premarket_record=premarket_record)
 through=watch.get("leverage",{}).get("date")
 watch["credit"]=update_credit(metrics,old,fetch_watch,expected,allowed,days)
 watch["trend_breadth"]=taiwan_market_breadth.refresh(fetch_watch,through,days)
 watch["request_stats"]=dict(watch_stats,limit=WATCH_MAX_REQUESTS)
 payload={"postclose_status":freshness.report(metrics,ledger,NOW,days),"taiwan_crash_watch":watch,"source_checks":old.get("source_checks",{}),"updated_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"request_stats":STATS,"source_failure_streaks":streaks,"metrics":metrics,"active_alerts":alerts,"pending_notifications":pending,"notes":["無資料不代表安全；免費端點可能延遲或停用","回撤基準：近一年最高收盤價","18項已列示，但尚未全部完成資料串接"]}
 OUT.parent.mkdir(parents=True,exist_ok=True)
 OUT.write_text(json.dumps(payload,ensure_ascii=False,indent=2))
 print("Updated:",sum(m["status"]=="ok" for m in metrics.values()),"full metrics;",len(alerts),"active alerts; requests",STATS["requests"],"failures",STATS["failure"])
if __name__=="__main__":main()
